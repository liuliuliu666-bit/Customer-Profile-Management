"""Check the production BOND health contract and notify a webhook.

The check fails closed on stale heartbeat, missing Chrome version, unwritable
browser directories, storage exhaustion, a non-401 anonymous API response, or a
health payload that is not explicitly healthy.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def fetch(url, *, timeout, method="GET"):
    request = Request(url, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, error.read()


def evaluate(base_url, timeout=8):
    failures = []
    health = {}
    try:
        status, body = fetch(base_url.rstrip("/") + "/api/address-evidence/health", timeout=timeout)
        if status != 200:
            failures.append(f"health endpoint returned {status}")
        else:
            health = json.loads(body.decode("utf-8"))
    except (OSError, URLError, ValueError) as error:
        failures.append(f"health endpoint unavailable: {type(error).__name__}")
    if health:
        if health.get("healthy") is not True:
            failures.append("healthy is not true")
        if health.get("status") not in {"running", "idle", "needs_login", "needs_network"}:
            failures.append(f"unexpected worker status: {health.get('status')}")
        if health.get("browser_state") not in {"running", "idle"}:
            failures.append(f"unexpected browser state: {health.get('browser_state')}")
        if not health.get("browser_version"):
            failures.append("Chrome version is missing")
        if health.get("profile_probe") != "writable":
            failures.append("browser profile is not writable")
        if health.get("temp_probe") != "writable":
            failures.append("browser temp is not writable")
        if health.get("storage_ok") is not True:
            failures.append("storage limit is exceeded")
        age = health.get("heartbeat_age_seconds")
        if not isinstance(age, (int, float)) or age > 20:
            failures.append("worker heartbeat is stale")
    try:
        status, _ = fetch(base_url.rstrip("/") + "/api/auth/me", timeout=timeout)
        if status != 401:
            failures.append(f"anonymous API check returned {status}, expected 401")
    except (OSError, URLError) as error:
        failures.append(f"anonymous API check unavailable: {type(error).__name__}")
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "healthy": not failures,
        "failures": failures,
        "health": health,
    }


def notify(url, payload, timeout):
    if not url:
        return None
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status
    except (HTTPError, URLError, OSError):
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.environ.get(
        "BOND_HEALTH_BASE_URL", "http://127.0.0.1:8871"))
    parser.add_argument("--timeout", type=float, default=8)
    parser.add_argument("--webhook", default=os.environ.get("BOND_ALERT_WEBHOOK"))
    args = parser.parse_args()
    result = evaluate(args.base_url, args.timeout)
    payload = {
        "service": "bond",
        "status": "healthy" if result["healthy"] else "unhealthy",
        "checked_at": result["checked_at"],
        "failures": result["failures"],
        "worker_status": result["health"].get("status"),
        "browser_state": result["health"].get("browser_state"),
        "heartbeat_age_seconds": result["health"].get("heartbeat_age_seconds"),
    }
    notify(args.webhook, payload, args.timeout)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
