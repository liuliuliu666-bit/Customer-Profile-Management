"""Validate a BOND deployment package and, on Linux, its host prerequisites."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


REQUIRED_FILES = (
    "release-manifest.json",
    "SHA256SUMS",
    "backend/app/api/local_case_api.py",
    "backend/requirements.txt",
    "frontend/dist/index.html",
    "deploy/api.env.example",
    "deploy/address-evidence.env.example",
    "deploy/health.env.example",
    "deploy/secrets.env.example",
    "deploy/bond-api.service",
    "deploy/bond-address-evidence-worker.service",
    "deploy/nginx-bond-tls.conf",
    "deploy/bond-health-alert.service",
    "deploy/release_tools.py",
)


def validate_static(root):
    failures = []
    for relative in REQUIRED_FILES:
        if not (root / relative).is_file():
            failures.append(f"missing file: {relative}")
    if (root / "frontend" / "dist" / "index.html").is_file():
        index = (root / "frontend" / "dist" / "index.html").read_text(encoding="utf-8")
        if "/assets/" not in index:
            failures.append("frontend index does not reference a production asset")
    api_env = root / "deploy" / "api.env.example"
    if api_env.is_file():
        text = api_env.read_text(encoding="utf-8")
        for key in (
            "BOND_LOCAL_ROOT=/srv/bond-data",
            "BOND_EVIDENCE_WORKER_MODE=subprocess",
            "BOND_ENV=production",
            "BOND_COOKIE_SECURE=1",
        ):
            if key not in text:
                failures.append(f"api environment is missing {key}")
    nginx = root / "deploy" / "nginx-bond-tls.conf"
    if nginx.is_file():
        text = nginx.read_text(encoding="utf-8")
        if "root /srv/bond/current/frontend/dist;" not in text:
            failures.append("Nginx must serve the immutable frontend dist")
        if "proxy_pass http://127.0.0.1:8871;" not in text:
            failures.append("Nginx API proxy must target loopback 8871")
        if "proxy_pass http://127.0.0.1:5183;" in text:
            failures.append("Nginx must not proxy the local Vite preview")
    return failures


def validate_host(root):
    failures = []
    if sys.version_info[:2] != (3, 10):
        failures.append(f"Python 3.10 required, found {sys.version.split()[0]}")
    for binary in ("google-chrome", "xvfb-run", "nginx", "sqlite3", "curl"):
        if shutil.which(binary) is None:
            failures.append(f"missing executable: {binary}")
    manifest = json.loads((root / "release-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("release", {}).get("git_commit") is None:
        failures.append("release manifest has no git commit")
    if manifest.get("database", {}).get("schema_version") is None:
        failures.append("release manifest has no database schema version")
    if not Path("/srv/bond-data").is_dir():
        failures.append("/srv/bond-data is missing")
    env_values = {}
    for env_name in (
            "/etc/bond/api.env",
            "/etc/bond/address-evidence.env",
            "/etc/bond/secrets.env",
            "/etc/bond/health.env",
    ):
        path = Path(env_name)
        if not path.is_file():
            failures.append(f"missing deployment environment: {env_name}")
            continue
        if path.stat().st_mode & 0o007:
            failures.append(f"environment file is accessible by others: {env_name}")
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" not in line or line.lstrip().startswith("#"):
                continue
            key, value = line.split("=", 1)
            env_values[key.strip()] = value.strip()
    required = {
        "BOND_LOCAL_ROOT": "/srv/bond-data",
        "BOND_ENV": "production",
        "BOND_COOKIE_SECURE": "1",
        "BOND_EVIDENCE_WORKER_MODE": "subprocess",
        "BOND_BROWSER_HEADLESS": "0",
        "BOND_BROWSER_PROFILE": "/srv/bond-data/browser-profile",
        "BOND_BROWSER_TEMP": "/srv/bond-data/browser-temp",
    }
    for key, expected in required.items():
        if env_values.get(key) != expected:
            failures.append(f"{key} must be {expected}")
    origin = env_values.get("BOND_FRONTEND_ORIGIN", "")
    if not origin.startswith("https://") or "example" in origin:
        failures.append("BOND_FRONTEND_ORIGIN must be the real HTTPS origin")
    if not env_values.get("BOND_TRUSTED_PROXIES"):
        failures.append("BOND_TRUSTED_PROXIES is not configured")
    if not env_values.get("BOND_INITIAL_SUPERADMIN_USERNAME"):
        failures.append("BOND_INITIAL_SUPERADMIN_USERNAME is not configured")
    current = Path("/srv/bond/current")
    if not current.is_symlink():
        failures.append("/srv/bond/current must be a release symlink")
    nginx_paths = (
        Path("/etc/nginx/sites-enabled/bond"),
        Path("/etc/nginx/conf.d/bond.conf"),
    )
    nginx_config = next((path for path in nginx_paths if path.exists()), None)
    if nginx_config is None:
        failures.append("installed BOND Nginx configuration is missing")
    else:
        text = nginx_config.read_text(encoding="utf-8")
        if "bond.example.com" in text:
            failures.append("installed Nginx configuration still contains the example domain")
    if shutil.which("nginx"):
        result = subprocess.run(["nginx", "-t"], text=True, capture_output=True)
        if result.returncode:
            failures.append("nginx -t failed")
    if shutil.which("systemd-analyze"):
        result = subprocess.run(
            [
                "systemd-analyze", "verify",
                "/etc/systemd/system/bond-api.service",
                "/etc/systemd/system/bond-address-evidence-worker.service",
            ],
            text=True,
            capture_output=True,
        )
        if result.returncode:
            failures.append("systemd-analyze verify failed")
    return failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--host", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    failures = validate_static(root)
    if args.host:
        if os.name == "nt":
            failures.append("host validation must run on the Linux production server")
        else:
            failures.extend(validate_host(root))
    result = {"ok": not failures, "root": str(root), "host_checked": args.host,
              "failures": failures}
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
