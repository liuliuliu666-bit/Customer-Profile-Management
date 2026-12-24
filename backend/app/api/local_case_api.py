"""新版隔离识别 API，通过回环启动器向 Pure Admin 提供既有 /api 契约。

接收同源会话和上传请求，返回档案、任务、OCR 与证据页。原件、任务和
字段操作都要求档案归属或管理员权限；随机启动握手用于识别正确的子进程。
"""
import argparse
from base64 import b64encode
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser, Parser
from getpass import getpass
from hashlib import sha256
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
import hmac
import io
import json
import os
import re
import secrets
import socket
import sqlite3
import sys
from tempfile import TemporaryFile
from time import monotonic
from urllib.parse import parse_qs, quote, unquote, urlsplit
import uuid

from backend.app.paths import WORKSPACE as ROOT
from backend.app import accounts, audit, dashboard, login_limiter
from backend.app.origin_policy import configured_origins, origin_allowed
from backend.app.agents.field_review import FieldReviewer, parse_verify_fields
from backend.app.agents.qwen_sorting import Config as QwenConfig, QwenVision, SortingVision
from backend.app.api import sorting_routes, upload_batch_routes
from backend.app.permissions import has_permission, require_permission, require_superadmin
from backend.app.services import address_evidence
from backend.app.services import image_reading
from backend.app.services import role_policy
from backend.app.services.ocr_runtime import create_ocr
from backend.app.storage import address_reviews, case_batches, local_case_store as cases, smarty_batches
from backend.app.storage import case_packages
from backend.app.storage.sorting_store import SortingStore
from backend.app.storage.upload_batches import UploadBatchStore
from backend.app.trusted_proxy import parse_networks, resolve_client_ip
MAX_BODY = cases.MAX_TOTAL + 1024**2
CASE_PATH = re.compile(r"/api/cases/(" + cases.CASE_NO + r")(?:/(jobs|documents|reprocess|restore|fields/[^/]+|documents/\d{1,18}/(?:type|name)|sheet-images/\d{1,2}/name|package(?:/zip|/manifest)?|sheet-images/\d{1,2}))?")
DOC_PATH = re.compile(r"/api/documents/(\d{1,18})/(file|text|page)")
JOB_PATH = re.compile(r"/api/jobs/(\d{1,18})/(retry|cancel)")
ADDRESS_PATH = re.compile(r"/api/address-reviews(?:/(" + cases.CASE_NO + r"))?")
ADDRESS_EXTERNAL_PATH = re.compile(r"/api/address-reviews/(" + cases.CASE_NO + r")/external")
SMARTY_SETTINGS_PATH = "/api/smarty/settings"
SMARTY_TEST_PATH = "/api/smarty/test"
SMARTY_BATCH_PATH = re.compile(r"/api/smarty/batches(?:/(\d+)(?:/(pause|resume|cancel|preview))?)?")
EVIDENCE_SESSION_PATH = re.compile(r"/api/address-evidence/session(?:/(open|resume))?")
EVIDENCE_CHALLENGE_PATH = re.compile(
    r"/api/address-evidence/session/challenges/(\d+)/(\d+)/(open|resume|view|\d+)")
EVIDENCE_SETTINGS_PATH = "/api/address-evidence/settings"
EVIDENCE_CASE_PATH = re.compile(
    r"/api/address-evidence/cases/(" + cases.CASE_NO +
    r")(?:/(collect(?:/auto)?|preflight)|/retry/([a-z_]+)|/versions/(\d+)/(invalid|note|summary|street-main)|/manual/([a-z_]+))?")
EVIDENCE_BATCH_PATH = re.compile(r"/api/address-evidence/batches(?:/(\d+)(?:/(pause|resume|cancel))?)?")
EVIDENCE_ACTIVITY_PATH = "/api/address-evidence/activity"
EVIDENCE_CONTROL_STOP_PATH = "/api/address-evidence/batches/stop"
BACKFILL_PATH = re.compile(
    r"/api/address-evidence/backfills(?:/preview|/(\d+)(?:/(pause|resume|cancel|concurrency))?)?")
ADDRESS_EVIDENCE_HEALTH = "/api/address-evidence/health"
ADDRESS_EVIDENCE_TAKEOVER = "/api/address-evidence/takeover"
ACCOUNT_PATH = re.compile(r"/api/accounts(?:/(\d+)(?:/(approve|enable|disable|reset-password|role|permissions|unlock))?)?")
INVITE_PATH = re.compile(r"/api/invites(?:/(\d+)/(revoke))?")
ROLE_POLICY_VERSION_PATH = re.compile(r"/api/role-policies/versions/(\d+)")
CASE_BATCH_PATH = re.compile(r"/api/case-batches(?:/(\d+)|/day/(\d{4}-\d{2}-\d{2}))?")
CASE_BATCH_DELETE_PATH = re.compile(r"/api/case-batches/(\d+)/delete")


class LocalServer(ThreadingHTTPServer):
    """回环 API 允许批量页并发分片；默认 backlog=5 会在 6 路以上瞬时拒绝连接。"""
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


def secrets_token():
    return secrets.token_urlsafe(32)


def image_decoder_status():
    """用内存 PNG 同时验 PIL 与 cv2；不读原件，供 health 和启动握手复用。"""
    result = {"pillow": "failed", "cv2": "failed", "image_decoder": "unavailable"}
    try:
        from PIL import Image
        import numpy as np
        buffer = io.BytesIO()
        Image.new("RGB", (16, 16), (30, 120, 200)).save(buffer, "PNG")
        png = buffer.getvalue()
        with Image.open(io.BytesIO(png)) as image:
            image.load()
            if image.size != (16, 16):
                raise ValueError("pillow_pixels")
        result["pillow"] = "ok"
    except (ImportError, OSError, ValueError, AttributeError):
        return result
    try:
        import cv2
        decoded = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
        if decoded is None or decoded.shape[:2] != (16, 16):
            raise ValueError("cv2_pixels")
        result["cv2"] = "ok"
    except (ImportError, OSError, ValueError, AttributeError):
        return result
    result["image_decoder"] = "ok"
    return result


def bounded_page(path, number):
    """Render the orientation used by OCR without exposing a filesystem path."""
    from PIL import Image
    from backend.app.services.image_reading import ProcessingLimit, UnreadableOriginal, oriented_rgb
    if path.suffix == ".pdf":
        import fitz
        with fitz.open(path) as pdf:
            if pdf.needs_pass or not 1 <= number <= min(cases.recognition.MAX_PDF_PAGES, len(pdf)):
                raise cases.ApiError(404, "原件页不存在")
            page = pdf[number - 1]
            scale = min(2, 1500 / max(page.rect.width, page.rect.height))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    else:
        if number != 1 and (path.suffix.lower() not in image_reading.MULTI_PAGE_SUFFIXES or
                            not 1 <= number <= cases.recognition.MAX_PAGES):
            raise cases.ApiError(404, "原件页无法预览")
        try:
            image = oriented_rgb(path, cases.recognition.MAX_PIXELS, number - 1)
        except (ProcessingLimit, UnreadableOriginal):
            raise cases.ApiError(404, "原件页无法安全预览") from None
        image.thumbnail((1500, 1500))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=88)
    return out.getvalue()


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 持久连接：批量上传一轮近三千次往返，避免每次重建 TCP；
    # 所有响应（含错误）都由 headers_for 下发准确的 Content-Length。
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        # No paths, query parameters, raw fields or OCR text in terminal logs.
        pass

    def do_GET(self):
        self.respond()

    def do_POST(self):
        self.respond()

    def do_PATCH(self):
        self.respond()

    def do_PUT(self):
        self.respond()

    def respond(self):
        self.connection.settimeout(35)
        self.principal = None
        length = self.headers.get("Content-Length", "")
        self.body_remaining = int(length) if length.isascii() and length.isdecimal() and len(length) <= 12 else 0
        try:
            self.route()
            self.discard_unconsumed_body()
        except cases.ApiError as exc:
            # 错误路径可能未读完请求体：关闭连接避免持久连接错位。
            self.close_connection = True
            self.json({"detail": exc.detail}, exc.status)
            self.finish_rejected_upload()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except (ValueError, TypeError, UnicodeError):
            self.close_connection = True
            self.json({"detail": "请求格式不正确"}, 400)
        except Exception:
            self.close_connection = True
            self.json({"detail": "本地服务处理失败，请重新查询档案或任务"}, 500)

    def discard_unconsumed_body(self):
        """Drain small unread request bodies so HTTP/1.1 keep-alive stays aligned."""
        remaining = self.body_remaining
        if not remaining:
            return
        if remaining > 64 * 1024:
            self.close_connection = True
            return
        deadline = monotonic() + 2
        try:
            while remaining and (left := deadline - monotonic()) > 0:
                self.connection.settimeout(left)
                block = self.rfile.read1(min(remaining, 64 * 1024))
                if not block:
                    break
                remaining -= len(block)
        except OSError:
            remaining = -1
        finally:
            try:
                self.connection.settimeout(35)
            except OSError:
                pass
        self.body_remaining = max(0, remaining)
        if remaining:
            self.close_connection = True

    def finish_rejected_upload(self):
        """先送完整错误响应和 FIN，再有界排空已有请求体，避免 Windows TCP reset 吞掉状态。"""
        if not self.body_remaining:
            return
        try:
            self.connection.shutdown(socket.SHUT_WR)
            deadline = monotonic() + 2
            while self.body_remaining and (left := deadline - monotonic()) > 0:
                self.connection.settimeout(left)
                block = self.rfile.read1(min(self.body_remaining, 64 * 1024))
                if not block:
                    break
                self.body_remaining -= len(block)
        except OSError:
            pass

    def route(self):
        url = urlsplit(self.path)
        path = unquote(url.path)
        query = {key: values[-1] for key, values in parse_qs(url.query).items()}
        ip = self.request_ip()
        if self.command == "GET" and path == "/api/local-recognition/health":
            if self.headers.get("X-Bond-Launcher") != self.server.launch_id:
                raise cases.ApiError(404, "找不到入口")
            return self.json({"service": "bond-local-recognition", "ready": True,
                              "python": sys.executable, "python_version": sys.version.split()[0],
                              "workers": self.server.store.workers,
                              **self.server.image_decoder,
                              **self.server.sorting.capabilities()})
        if self.command == "GET" and path == ADDRESS_EVIDENCE_HEALTH:
            return self.json(address_evidence.health(self.server.store))
        if self.command != "GET":
            self.require_origin()
            self.require_csrf()
        if path == "/api/auth/csrf" and self.command == "GET":
            token = secrets_token()
            return self.json({"csrf_token": token}, cookies=[self.csrf_cookie(token)])
        store = self.server.store
        token = self.token()
        if path == "/api/auth/login" and self.command == "POST":
            body = self.read_json()
            allowed, retry = login_limiter.allow(
                store.root, ip, body.get("username"),
                window=getattr(self.server, "login_window", 60),
                ip_limit=getattr(self.server, "login_ip_limit", 60),
                user_limit=getattr(self.server, "login_user_limit", 10),
            )
            if not allowed:
                accounts.audit_login(store, body.get("username"), False, ip, reason="登录限速")
                return self.json({"detail": f"登录请求过快，请在 {retry} 秒后重试"},
                                 status=429, headers={"Retry-After": str(retry)})
            user, token = accounts.login(store, body.get("username"), body.get("password"), ip)
            csrf = self.csrf_token() or secrets_token()
            return self.json({"user": user}, cookies=[self.cookie_value(token), self.csrf_cookie(csrf)])
        if path == "/api/auth/register" and self.command == "POST":
            registered = accounts.register(store, self.read_json(), ip)
            csrf = self.csrf_token() or secrets_token()
            return self.json({"user": registered}, status=201, cookies=[self.csrf_cookie(csrf)])
        user = store.user(token)
        user["ip"] = ip
        self.principal = user
        if path == "/api/auth/me" and self.command == "GET":
            csrf = self.csrf_token()
            return self.json({"user": user}, cookies=[self.csrf_cookie(csrf)] if not csrf else None)
        if path == "/api/auth/logout" and self.command == "POST":
            store.logout(token)
            with store.db(write=True) as db:
                audit.record(db, user, "auth.logout", target_id=user["id"], resource="session", ip=ip)
            return self.json({"ok": True}, cookies=[self.cookie_value("", 0), self.csrf_cookie("", 0)])
        if path == ADDRESS_EVIDENCE_TAKEOVER and self.command == "GET":
            return self.json(address_evidence.takeover(store, query.get("token", "")))
        if path == "/api/dashboard" and self.command == "GET":
            require_superadmin(user)
            return self.json(dashboard.snapshot(store))
        if path == "/api/audit" and self.command == "GET":
            require_permission(user, "audit.view")
            return self.json(audit.list_logs(store, user, query))
        if path == "/api/roles" and self.command == "GET":
            require_permission(user, "user.manage")
            return self.json(accounts.permission_matrix(user))
        if path == "/api/role-policies" and self.command == "GET":
            require_permission(user, "user.manage")
            return self.json(role_policy.current(store))
        if path == "/api/role-policies/publish" and self.command == "POST":
            require_superadmin(user)
            return self.json(role_policy.publish(
                store, user, self.read_json().get("entries"), ip=ip), 201)
        policy_version = ROLE_POLICY_VERSION_PATH.fullmatch(path)
        if policy_version and self.command == "GET":
            require_permission(user, "user.manage")
            return self.json(role_policy.version(store, int(policy_version[1])))
        invite_match = INVITE_PATH.fullmatch(path)
        if invite_match:
            require_permission(user, "user.manage")
            invite_id, invite_action = invite_match.groups()
            if self.command == "GET":
                return self.json(accounts.list_invites(store, user))
            if self.command == "POST":
                if invite_id and invite_action == "revoke":
                    accounts.revoke_invite(store, user, int(invite_id), ip)
                    return self.json({"ok": True})
                return self.json(accounts.create_invite(store, user, self.read_json().get("role", "user"), ip), 201)
        account_match = ACCOUNT_PATH.fullmatch(path)
        if account_match:
            require_permission(user, "user.manage")
            account_id = int(account_match[1]) if account_match[1] else None
            action = account_match[2]
            if self.command == "GET" and account_id is None:
                return self.json(accounts.list_accounts(store, user, query))
            if self.command == "GET" and account_id is not None and not action:
                return self.json(accounts.account_detail(store, user, account_id))
            if self.command == "POST" and account_id is not None:
                if action == "approve":
                    return self.json(accounts.update_status(store, user, account_id, "active", ip))
                if action == "enable":
                    return self.json(accounts.update_status(store, user, account_id, "active", ip))
                if action == "disable":
                    return self.json(accounts.update_status(store, user, account_id, "disabled", ip))
                if action == "unlock":
                    accounts.unlock(store, user, account_id, ip)
                    return self.json(accounts.account_detail(store, user, account_id))
                body = self.read_json()
                if action == "reset-password":
                    accounts.reset_password(store, user, account_id, body.get("password"), ip)
                    return self.json(accounts.account_detail(store, user, account_id))
                if action == "role":
                    return self.json(accounts.change_role(store, user, account_id, body.get("role"), ip))
                if action == "permissions":
                    return self.json(accounts.set_permissions(store, user, account_id, body.get("overrides"), ip))
            raise cases.ApiError(404, "账号入口不存在")
        matched = ADDRESS_PATH.fullmatch(path)
        external_match = ADDRESS_EXTERNAL_PATH.fullmatch(path)
        batch_match = SMARTY_BATCH_PATH.fullmatch(path)
        evidence_session = EVIDENCE_SESSION_PATH.fullmatch(path)
        evidence_case = EVIDENCE_CASE_PATH.fullmatch(path)
        evidence_batch = EVIDENCE_BATCH_PATH.fullmatch(path)
        backfill = BACKFILL_PATH.fullmatch(path)
        if path == "/api/address-evidence/backfills/preview" and self.command == "POST":
            require_permission(user, "address.auto")
            return self.json(address_evidence.backfill_preview(store))
        if path == "/api/address-evidence/backfills" and self.command == "POST":
            require_permission(user, "address.auto")
            body = self.read_json()
            return self.json(address_evidence.create_backfill(
                store, user, body.get("case_nos"), bool(body.get("confirmed"))), 202)
        if backfill and backfill[1] and not backfill[2] and self.command == "GET":
            if user["role"] not in ("admin", "superadmin"):
                raise cases.ApiError(403, "仅管理员可查看全库补跑")
            return self.json(address_evidence.get_backfill(store, user, int(backfill[1])))
        if backfill and backfill[1] and backfill[2] and self.command == "POST":
            require_permission(user, "address.auto")
            body = self.read_json() if backfill[2] == "concurrency" else {}
            return self.json(address_evidence.backfill_command(
                store, user, int(backfill[1]), backfill[2], body.get("max_workers")))
        if path == EVIDENCE_SETTINGS_PATH and self.command == "GET":
            require_permission(user, "address.view")
            return self.json(address_evidence.settings(store))
        if path == EVIDENCE_SETTINGS_PATH and self.command == "POST":
            require_permission(user, "address.auto")
            body = self.read_json()
            if "auto_enabled" in body:
                return self.json(address_evidence.set_auto(store, user, bool(body["auto_enabled"])))
            return self.json(address_evidence.update_settings(store, user, body))
        challenge = EVIDENCE_CHALLENGE_PATH.fullmatch(path)
        if challenge:
            require_permission(user, "address.takeover")
            item, challenge_id, action = challenge.groups()
            if self.command == "POST" and action in ("open", "resume"):
                # Drain the request body before polling over the same HTTP connection.
                body = self.read_json()
                return self.json(address_evidence.challenge_command(
                    store, user, int(item), int(challenge_id), action, viewer=body.get("viewer") is True), 202)
            if self.command == "POST" and action == "view":
                return self.json(address_evidence.challenge_view(
                    store, user, int(item), int(challenge_id), self.read_json(4096)))
            if self.command == "GET" and action.isdecimal():
                return self.json(address_evidence.challenge_command_status(
                    store, user, int(item), int(challenge_id), int(action)))
        if evidence_session and self.command == "GET" and not evidence_session[1]:
            require_permission(user, "address.view")
            return self.json(address_evidence.session_state(store))
        if evidence_session and self.command == "POST" and evidence_session[1] == "open":
            require_permission(user, "address.takeover")
            result = address_evidence.open_login(store, user, self.read_json().get("domain"))
            with store.db(write=True) as db:
                audit.record(db, user, "address.takeover_open", resource="browser_session", ip=user.get("ip", ""))
            return self.json(result)
        if evidence_session and self.command == "POST" and evidence_session[1] == "resume":
            require_permission(user, "address.takeover")
            result = address_evidence.resume_session(store, user)
            with store.db(write=True) as db:
                audit.record(db, user, "address.takeover_resume", resource="browser_session", ip=user.get("ip", ""))
            return self.json(result)
        if evidence_case and self.command == "GET" and evidence_case[5] == "summary":
            require_permission(user, "address.view")
            return self.bytes(address_evidence.smarty_summary(
                store, user, evidence_case[1], int(evidence_case[4])), "image/png")
        if evidence_case and self.command == "GET" and not evidence_case[2]:
            require_permission(user, "address.view")
            return self.json(address_evidence.detail(store, user, evidence_case[1]))
        if evidence_case and evidence_case[2] == "preflight" and self.command == "GET":
            if not has_permission(user, "address.collect"):
                return self.json({
                    "case_no": evidence_case[1],
                    "eligible": False,
                    "code": "permission_denied",
                    "message": "当前账号没有采集权限",
                    "active_batch_id": None,
                    "valid_kinds": [],
                    "address_candidates": [],
                }, 403)
            return self.json(address_evidence.preflight(store, user, evidence_case[1]))
        if evidence_case and evidence_case[2] == "collect/auto" and self.command == "POST":
            require_permission(user, "address.collect")
            number = evidence_case[1]
            with store.db() as db:
                store.require_case(db, number, user)
            result = address_evidence.auto_collect(store, number)
            if result is None:
                raise cases.ApiError(409, "当前档案无需自动采集")
            self.audit_case(user, "address.collect_auto", number, f"batch:{result['id']}")
            return self.json(result, 202)
        if evidence_case and self.command == "POST" and evidence_case[2] == "collect":
            require_permission(user, "address.collect")
            result = address_evidence.collect_one(store, user, evidence_case[1])
            self.audit_case(user, "address.collect", evidence_case[1], f"batch:{result['id']}")
            return self.json(result, 202)
        if path == EVIDENCE_ACTIVITY_PATH and self.command == "GET":
            require_permission(user, "address.view")
            return self.json(address_evidence.activity(store, user))
        if path == "/api/address-evidence/batches/control/preview" and self.command == "POST":
            from backend.app.services import address_control
            require_permission(user, "address.collect")
            return self.json(address_control.preview(store, user, self.read_json()))
        if path == "/api/address-evidence/batches/control/confirm" and self.command == "POST":
            from backend.app.services import address_control
            require_permission(user, "address.collect")
            return self.json(address_control.confirm(store, user, self.read_json().get("token")), 202)
        if path == EVIDENCE_CONTROL_STOP_PATH and self.command == "POST":
            require_permission(user, "address.collect")
            return self.json(address_evidence.stop_control_group(
                store, user, self.read_json().get("launch_group")))
        if path == "/api/address-evidence/batches/streets" and self.command == "POST":
            require_permission(user, "address.retry")
            require_permission(user, "address.collect")
            return self.json(address_evidence.refresh_streets(store, user, self.read_json().get("case_nos")), 202)
        if evidence_case and self.command == "POST" and evidence_case[5] == "street-main":
            require_permission(user, "address.manual")
            result = address_evidence.select_street(store, user, evidence_case[1], int(evidence_case[4]),
                                                    self.read_json().get("index"))
            self.audit_case(user, "address.manual", evidence_case[1], f"street-main:{evidence_case[4]}")
            return self.json(result)
        if evidence_case and self.command == "POST" and evidence_case[3]:
            require_permission(user, "address.retry")
            result = address_evidence.retry(store, user, evidence_case[1], evidence_case[3])
            self.audit_case(user, "address.retry", evidence_case[1], f"kind:{evidence_case[3]}")
            return self.json(result, 202)
        if evidence_case and self.command == "POST" and evidence_case[4] and evidence_case[5] == "invalid":
            require_permission(user, "address.invalidate")
            result = address_evidence.invalidate(store, user, evidence_case[1], int(evidence_case[4]))
            self.audit_case(user, "address.invalidate", evidence_case[1], f"version:{evidence_case[4]}")
            return self.json(result)
        if evidence_case and self.command == "PATCH" and evidence_case[4] and evidence_case[5] == "note":
            require_permission(user, "address.review")
            body = self.read_json()
            result = address_evidence.note(store, user, evidence_case[1],
                                           int(evidence_case[4]), body.get("note"))
            self.audit_case(user, "address.note", evidence_case[1], f"version:{evidence_case[4]}")
            return self.json(result)
        if evidence_case and self.command == "POST" and evidence_case[6]:
            require_permission(user, "address.manual")
            files, _ = self.read_upload()
            result = address_evidence.upload_manual(store, user, evidence_case[1], evidence_case[6], files)
            self.audit_case(user, "address.manual", evidence_case[1], f"kind:{evidence_case[6]}")
            return self.json(result)
        if evidence_batch and self.command == "POST" and not evidence_batch[1]:
            require_permission(user, "address.collect")
            body = self.read_json()
            case_nos = body.get("case_nos") or []
            if not case_nos:
                listed = address_reviews.list_reviews(store, user, {**query, "limit": "150", "offset": "0"})
                case_nos = [item["case_no"] for item in listed["items"]]
            if body.get("preview_only"):
                return self.json(address_evidence.preview(store, user, case_nos))
            result = address_evidence.create(store, user, case_nos,
                                             kinds=tuple(body.get("kinds") or address_evidence.KINDS),
                                             confirmed=bool(body.get("confirmed")),
                                             launch_group=body.get("launch_group"),
                                             scope=body.get("scope"))
            with store.db(write=True) as db:
                audit.record(db, user, "address.batch_create", target_id=None,
                             resource=f"batch:{result['id']}", after={"cases": result["total"]},
                             ip=user.get("ip", ""))
            return self.json(result, 202)
        if evidence_batch and evidence_batch[1] and evidence_batch[2] and self.command == "POST":
            require_permission(user, "address.collect")
            action = evidence_batch[2]
            result = address_evidence.command(store, user, int(evidence_batch[1]), action)
            with store.db(write=True) as db:
                audit.record(db, user, "address.batch_" + action, resource=f"batch:{evidence_batch[1]}",
                             after={"status": result["status"]}, ip=user.get("ip", ""))
            return self.json(result)
        if evidence_batch and evidence_batch[1] and self.command == "GET":
            require_permission(user, "address.view")
            return self.json(address_evidence.get_batch(store, user, int(evidence_batch[1])))
        if external_match and self.command == "POST":
            require_permission(user, "address.collect")
            result = address_reviews.verify_external(store, external_match[1], user, self.read_json())
            self.audit_case(user, "address.external", external_match[1], "smarty")
            return self.json(result)
        if path == SMARTY_SETTINGS_PATH and self.command == "GET":
            require_permission(user, "config.smarty")
            return self.json(address_reviews.settings(store, user))
        if path == SMARTY_SETTINGS_PATH and self.command == "PUT":
            require_permission(user, "config.smarty")
            body = self.read_json()
            before = address_reviews.settings(store, user)
            result = address_reviews.save_settings(store, user, body)
            with store.db(write=True) as db:
                audit.record(db, user, "config.smarty", resource="config:smarty",
                             before=before, after=result, ip=user.get("ip", ""))
            return self.json(result)
        if path == SMARTY_TEST_PATH and self.command == "POST":
            require_permission(user, "config.smarty")
            return self.json(address_reviews.test_connection(store, user))
        if batch_match and self.command == "POST":
            require_permission(user, "address.collect")
            if batch_match[1] and batch_match[2]:
                return self.json(smarty_batches.command(store, user, int(batch_match[1]), batch_match[2]))
            body = self.read_json()
            case_nos = body.get("case_nos") or []
            if not case_nos:
                listed = address_reviews.list_reviews(store, user, {**query, "limit": "150", "offset": "0"})
                case_nos = [item["case_no"] for item in listed["items"]]
            if body.get("preview_only"):
                return self.json(smarty_batches.preview(store, user, case_nos))
            return self.json(smarty_batches.create(store, user, case_nos, confirmed=bool(body.get("confirmed"))))
        if batch_match and batch_match[1] and self.command == "GET":
            require_permission(user, "address.view")
            return self.json(smarty_batches.get(store, user, int(batch_match[1])))
        if matched and self.command == "GET" and not matched[1]:
            require_permission(user, "address.view")
            return self.json(address_reviews.list_reviews(store, user, query))
        if matched and matched[1] and self.command == "GET":
            require_permission(user, "address.view")
            return self.json(address_reviews.detail(store, matched[1], user))
        if matched and matched[1] and self.command in ("POST", "PUT"):
            require_permission(user, "address.review")
            result = address_reviews.save(store, matched[1], user, self.read_json())
            self.audit_case(user, "address.review", matched[1], "manual_review")
            return self.json(result)
        if path == "/api/registry/case-counts" and self.command == "GET":
            require_permission(user, "address.view")
            return self.json({"counts": {}})
        if path == "/api/sorting" or path.startswith("/api/sorting/"):
            require_permission(user, "address.view")
            return sorting_routes.dispatch(self, self.server.sorting, path, query, user, bounded_page)
        if path == "/api/upload-batches" or path.startswith("/api/upload-batches/"):
            require_permission(user, "case.create")
            return upload_batch_routes.dispatch(self, self.server.batches, path, query, user)
        batch_delete_match = CASE_BATCH_DELETE_PATH.fullmatch(path)
        if batch_delete_match:
            require_permission(user, "case.delete")
            if self.command != "POST":
                raise cases.ApiError(404, "批次档案入口不存在")
            return self.json(store.delete_case_batch(user, int(batch_delete_match.group(1))))
        batch_match = CASE_BATCH_PATH.fullmatch(path)
        if batch_match:
            require_permission(user, "address.view")
            batch_id_value, batch_day_value = batch_match.groups()
            if batch_id_value is None and batch_day_value is None and self.command == "GET":
                return self.json(case_batches.list_for_user(store, user, query.get("day", "")))
            if batch_id_value is None and batch_day_value is None and self.command == "POST":
                require_permission(user, "case.create")
                body = self.read_json()
                with store.db(write=True) as db:
                    batch_id = case_batches.create(
                        db, user, body.get("name", ""), body.get("note", ""),
                        archive_name=body.get("archive_name", ""),
                        case_type=body.get("case_type", ""))
                    audit.record(db, user, "case.batch_create", resource=f"case-batch:{batch_id}",
                                 after={"name": body.get("name", ""),
                                        "archive_name": body.get("archive_name", ""),
                                        "case_type": body.get("case_type", "")},
                                 ip=user.get("ip", ""))
                return self.json({"batch": case_batches.get_for_user(store, user, batch_id)}, 201)
            if batch_day_value is not None and self.command == "GET":
                return self.json({"archive": case_batches.get_day_for_user(store, user, batch_day_value)})
            if batch_day_value is not None and self.command == "PATCH":
                require_permission(user, "case.edit")
                body = self.read_json()
                with store.db(write=True) as db:
                    before, after = case_batches.rename_day(
                        db, user, batch_day_value, body.get("name", ""))
                    audit.record(db, user, "case.archive_day_rename",
                                 resource=f"case-archive-day:{batch_day_value}",
                                 before={"name": before}, after={"name": after}, ip=user.get("ip", ""))
                return self.json({"archive": case_batches.get_day_for_user(store, user, batch_day_value)})
            if batch_id_value is not None and self.command == "GET":
                return self.json({"batch": case_batches.get_for_user(store, user, int(batch_id_value))})
            if batch_id_value is not None and self.command == "PATCH":
                require_permission(user, "case.edit")
                body = self.read_json()
                with store.db(write=True) as db:
                    before, after = case_batches.rename(
                        db, user, int(batch_id_value), body.get("name", ""))
                    audit.record(db, user, "case.batch_rename",
                                 resource=f"case-batch:{batch_id_value}",
                                 before={"name": before}, after={"name": after}, ip=user.get("ip", ""))
                return self.json({"batch": case_batches.get_for_user(store, user, int(batch_id_value))})
            raise cases.ApiError(404, "批次档案入口不存在")
        if path == "/api/cases":
            if self.command == "GET":
                require_permission(user, "address.view")
                return self.json(store.list_cases(user, query))
            if self.command == "POST":
                require_permission(user, "case.create")
                files, form = self.read_upload()
                if form.get("case_no", "").strip():
                    raise cases.ApiError(422, "新档案编号由系统按北京时间自动生成")
                result = store.store_upload(user, files, kind=form.get("case_type", ""), note=form.get("note", ""),
                                            role=form.get("role", "primary"), rejected=self.client_rejections(form),
                                            batch_id=form.get("batch_id") or None,
                                            batch_name=form.get("batch_name", ""),
                                            archive_name=form.get("archive_name", ""))
                with store.db(write=True) as db:
                    audit.record(db, user, "case.create", case_no=result["case"]["case_no"],
                                 resource=f"case:{result['case']['case_no']}",
                                 after={"documents": result["upload"]["added"]}, ip=user.get("ip", ""))
                return self.json(result, 201)
        # package-batch / delete-batch 会被 CASE_PATH 当作档案编号，必须先于其匹配。
        if path == "/api/cases/progress-sheet" and self.command == "POST":
            # 进度表导出：按日期区间（start/end，含端点）取已建档案生成 34 列 xlsx。
            require_permission(user, "case.package")
            body = self.read_json()
            start = str(body.get("start") or "").strip()
            end = str(body.get("end") or "").strip()
            raw_batches = body.get("batch_ids") or []
            if not isinstance(raw_batches, list) or len(raw_batches) > 1000:
                raise cases.ApiError(422, "导出批次参数无效")
            batch_ids: list[int | str] = []
            for item in raw_batches:
                if item == "ungrouped":
                    normalized: int | str = "ungrouped"
                elif isinstance(item, int) and not isinstance(item, bool) and item > 0:
                    normalized = item
                elif isinstance(item, str) and re.fullmatch(r"\d{1,18}", item.strip()) and int(item) > 0:
                    normalized = int(item)
                else:
                    raise cases.ApiError(422, "导出批次参数无效")
                if normalized not in batch_ids:
                    batch_ids.append(normalized)
            for value in (start, end):
                if value and not re.fullmatch(r"\d{4}-?\d{2}-?\d{2}", value):
                    raise cases.ApiError(422, "日期格式应为 YYYY-MM-DD")
            from backend.app.services import progress_sheet
            store_cases, doc_rows = progress_sheet.load_cases_for_range(
                store, user, start, end, batch_ids=batch_ids)
            xlsx_bytes = progress_sheet.build_progress_xlsx(store_cases, doc_rows)
            stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M")
            if batch_ids:
                batch_label = str(batch_ids[0]) if len(batch_ids) == 1 else f"{len(batch_ids)}batches"
                label = "batch-" + batch_label
            else:
                label = f"{start.replace('-', '') or 'all'}-{end.replace('-', '') or 'all'}"
            self.headers_for(200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             len(xlsx_bytes),
                             disposition="attachment; filename*=UTF-8''" +
                             quote(f"progress-{label}-{stamp}.xlsx", safe=""))
            self.wfile.write(xlsx_bytes)
            with store.db(write=True) as db:
                audit.record(db, user, "case.progress_sheet", resource=f"cases:{len(store_cases)}",
                             after={"start": start, "end": end, "batch_ids": batch_ids}, ip=user.get("ip", ""))
            return
        if path == "/api/cases/package-batch" and self.command == "POST":
            require_permission(user, "case.package")
            numbers = self.read_json().get("case_nos")
            with TemporaryFile() as package:
                report = case_packages.write_batch_zip(package, store, numbers, user)
                size = package.tell()
                package.seek(0)
                stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M")
                summary = b64encode(json.dumps(case_packages.batch_summary(report), ensure_ascii=False,
                                               separators=(",", ":")).encode()).decode()
                self.headers_for(200, "application/zip", size, headers={"X-Package-Summary": summary},
                                 disposition="attachment; filename*=UTF-8''" +
                                 quote(f"bond-packages-{stamp}.zip", safe=""))
                while chunk := package.read(256 * 1024):
                    self.wfile.write(chunk)
            with store.db(write=True) as db:
                audit.record(db, user, "case.package_batch", resource=f"cases:{report['counts']['total']}",
                             after={"exported": [item["case_no"] for item in report["cases"] if item["status"] == "exported"],
                                    "others": {item["case_no"]: item["reason_code"] for item in report["cases"]
                                               if item["status"] != "exported"}},
                             ip=user.get("ip", ""))
            return
        if path == "/api/cases/delete-batch" and self.command == "POST":
            require_permission(user, "case.delete")
            body = self.read_json()
            if body.get("confirm") is not True or not isinstance(body.get("case_nos"), list):
                raise cases.ApiError(422, "请确认批量删除操作并提供档案列表")
            return self.json(store.delete_batch(user, body["case_nos"]))
        match = CASE_PATH.fullmatch(path)
        if match:
            return self.case_route(store, user, query, *match.groups())
        match = DOC_PATH.fullmatch(path)
        if match and self.command == "GET":
            require_permission(user, "address.view")
            return self.document_route(store, user, int(match[1]), match[2], query)
        match = JOB_PATH.fullmatch(path)
        if match and self.command == "POST":
            require_permission(user, "case.job")
            result = store.change_job(int(match[1]), user, match[2])
            self.audit_case(user, "case.job_" + match[2], result["job"]["case_no"], f"job:{match[1]}")
            return self.json(result)
        raise cases.ApiError(404, "此入口未接入该操作")

    def case_route(self, store, user, query, number, action):
        if self.command == "GET":
            if action is None:
                require_permission(user, "address.view")
                return self.json(store.detail(number, user))
            if action == "jobs":
                require_permission(user, "case.job")
                return self.json(store.jobs(number, user))
            if action and action.startswith("sheet-images/"):
                data, content_type = store.sheet_image(number, user, int(action.rsplit("/", 1)[1]))
                self.headers_for(200, content_type, len(data))
                self.wfile.write(data)
                return
            if action in ("package", "package/zip", "package/manifest"):
                require_permission(user, "case.package")
                plan, documents = case_packages.preview(store, number, user)
                if action == "package":
                    return self.json(plan)
                if action == "package/manifest":
                    if query.get("version") and query["version"] != plan["version"]:
                        raise cases.ApiError(409, "材料包已变化，请重新预览")
                    return self.json(case_packages.manifest(plan))
                if query.get("version") != plan["version"]:
                    raise cases.ApiError(409, "材料包已变化，请重新预览")
                with TemporaryFile() as package:
                    case_packages.write_zip(package, store, plan, documents)
                    size = package.tell()
                    package.seek(0)
                    self.headers_for(200, "application/zip", size, disposition="attachment; filename*=UTF-8''" +
                                     quote(plan["folder"] + ".zip", safe=""))
                    while chunk := package.read(256 * 1024):
                        self.wfile.write(chunk)
                    return
        if self.command == "POST":
            if action == "reprocess":
                require_permission(user, "case.job")
                result = store.reprocess(number, user, query.get("force") == "true")
                self.audit_case(user, "case.reprocess", number,
                                f"job:{result['job']['id'] if result.get('job') else ''}")
                return self.json(result)
            if action == "restore":
                require_permission(user, "case.delete")
                return self.json(store.restore(user, number))
            if action == "documents":
                require_permission(user, "case.create")
                with store.db() as db:
                    store.require_case(db, number, user)
                files, form = self.read_upload()
                result = store.store_upload(user, files, number=number, role=form.get("role", "primary"),
                                            rejected=self.client_rejections(form))
                with store.db(write=True) as db:
                    audit.record(db, user, "case.documents.append", case_no=number, resource=f"case:{number}",
                                 after={"documents": result["upload"]["added"]}, ip=user.get("ip", ""))
                return self.json(result)
        if self.command == "PATCH" and action and action.startswith("fields/"):
            require_permission(user, "case.edit")
            key = action.split("/", 1)[1]
            payload = self.read_json()
            result = store.edit(number, key, payload.get("value"), user)
            adoption = {item: payload[item] for item in ("candidate_group", "candidate_value")
                        if isinstance(payload.get(item), str) and 0 < len(payload[item]) <= 300}
            if isinstance(payload.get("merge_variants"), bool):
                adoption["merge_variants"] = payload["merge_variants"]
            self.audit_case(user, "case.field_edit", number, f"field:{key}", adoption or None)
            return self.json(result)
        if self.command == "PATCH" and action and (action.endswith("/name") and
                                                    action.startswith(("documents/", "sheet-images/"))):
            require_permission(user, "case.edit")
            section, position, _ = action.split("/")
            source = "document" if section == "documents" else "sheet"
            result = case_packages.set_name(store, number, source, int(position), self.read_json().get("name"), user)
            self.audit_case(user, "case.file_rename", number, f"{source}:{position}")
            return self.json(result)
        if self.command == "PATCH" and action and action.startswith("documents/"):
            require_permission(user, "case.edit")
            document_id = int(action.split("/")[1])
            result = case_packages.set_type(store, number, document_id, self.read_json().get("kind"), user)
            self.audit_case(user, "case.material_type", number, f"document:{document_id}")
            return self.json(result)
        raise cases.ApiError(404, "此入口未接入该操作")

    def document_route(self, store, user, doc_id, action, query):
        doc = store.require_document(doc_id, user)
        path = store.originals / doc["path"]
        if not path.is_file():
            raise cases.ApiError(404, "原件不存在")
        if action == "text":
            cached = json.loads(doc["cached"]) if doc["cached"] else {}
            rows = cached.get("rows", [])
            lines = [[row[2], row[0]] for row in rows if isinstance(row[2], int)]
            return self.json({"text": "\n".join(row[0] for row in rows), "lines": lines,
                              "locations": cached.get("locations", {})})
        if action == "page":
            try:
                image = bounded_page(path, int(query.get("page", 1)))
            except (ValueError, OSError, RuntimeError):
                raise cases.ApiError(404, "无法预览该页原件") from None
            return self.bytes(image, "image/jpeg")
        disposition = ("inline" if path.suffix in (".pdf", ".jpg", ".jpeg", ".jfif", ".jpe", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff") else "attachment") + "; filename*=UTF-8''" + quote(doc.get("display_name") or doc["filename"], safe="")
        evidence_image = doc.get("role", "").startswith("evidence") and doc.get("mime", "").startswith("image/")
        cache_control = "private, max-age=300, stale-while-revalidate=60" if evidence_image else "no-store"
        etag = '"' + doc["digest"] + '"' if evidence_image else None
        if etag and self.headers.get("If-None-Match") == etag:
            self.headers_for(304, doc["mime"], 0, cache_control=cache_control, etag=etag)
            return
        try:
            with path.open("rb") as original:
                self.headers_for(200, doc["mime"], path.stat().st_size, disposition=disposition,
                                 cache_control=cache_control, etag=etag)
                while chunk := original.read(256 * 1024):
                    self.wfile.write(chunk)
        except FileNotFoundError:
            raise cases.ApiError(404, "原件不存在") from None

    def audit_case(self, user, action, number, resource="", after=None):
        with self.server.store.db(write=True) as db:
            audit.record(db, user, action, case_no=number, resource=f"case:{number}:{resource}"[:240],
                         after=after, ip=user.get("ip", ""))

    def token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            return cookie[self.server.cookie_name].value if self.server.cookie_name in cookie else ""
        except CookieError:
            return ""

    def request_ip(self):
        return resolve_client_ip(
            self.client_address[0], self.headers.get("X-Forwarded-For", ""),
            getattr(self.server, "trusted_proxies", parse_networks()),
        )

    def require_origin(self):
        actual = self.headers.get("Origin", "").strip()
        allowed = getattr(self.server, "allowed_origins", None)
        if allowed is None:
            allowed = frozenset({self.server.frontend_origin})
        accepted = origin_allowed(actual, allowed)
        print(
            "[origin] actual=" + (actual or "<missing>") +
            " allowed=" + ",".join(sorted(allowed)) +
            " result=" + ("allowed" if accepted else "rejected"),
            file=sys.stderr,
            flush=True,
        )
        if not accepted:
            raise cases.ApiError(403, "请求来源不在允许列表，请从正式入口重试")

    def csrf_token(self):
        name = getattr(self.server, "csrf_cookie_name", self.server.cookie_name + "_csrf")
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            return cookie[name].value if name in cookie else ""
        except CookieError:
            return ""

    def require_csrf(self):
        cookie = self.csrf_token()
        header = self.headers.get("X-CSRF-Token", "")
        if not cookie or not header or not hmac.compare_digest(cookie, header):
            raise cases.ApiError(403, "CSRF 校验失败，请刷新页面后重试")

    def secure_suffix(self):
        return "; Secure" if getattr(self.server, "cookie_secure", False) else ""

    def cookie_value(self, value, age=8 * 3600):
        return (f"{self.server.cookie_name}={value}; Path=/api; HttpOnly; SameSite=Lax; "
                f"Max-Age={age}{self.secure_suffix()}")

    def csrf_cookie(self, value, age=8 * 3600):
        name = getattr(self.server, "csrf_cookie_name", self.server.cookie_name + "_csrf")
        return f"{name}={value}; Path=/; SameSite=Lax; Max-Age={age}{self.secure_suffix()}"

    def body(self, limit):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise cases.ApiError(411, "缺少请求长度") from None
        if length < 1 or length > limit:
            raise cases.ApiError(413, "请求超出本地上传限制")
        raw = self.rfile.read(length)
        self.body_remaining = max(0, length - len(raw))
        if len(raw) != length:
            raise cases.ApiError(400, "上传未完整接收")
        if self.principal is not None:
            # 会话在传输过程中也可能过期，落库前按原 Cookie 再验证。
            self.server.store.user(self.token())
        return raw

    def read_json(self, limit=64 * 1024):
        value = json.loads(self.body(limit))
        if not isinstance(value, dict):
            raise ValueError("json_object_required")
        return value

    def read_upload(self):
        content_type = self.headers.get("Content-Type", "")
        if self.headers.get_content_type() != "multipart/form-data" or len(content_type) > 200 or "\n" in content_type:
            raise cases.ApiError(415, "请用材料上传表单提交")
        mime = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + self.body(MAX_BODY))
        if not mime.is_multipart() or mime.defects:
            raise ValueError("invalid_multipart")
        files, form = [], {}
        for part in mime.iter_parts():
            key = part.get_param("name", header="content-disposition")
            if part.is_multipart() or part.get("Content-Transfer-Encoding") is not None:
                raise ValueError("invalid_part")
            payload = part.get_payload(decode=True)
            if key == "files":
                # Browser multipart filenames carry UTF-8 rather than RFC 2231.
                name = part.get_filename() or ""
                if "\ufffd" in name:
                    raw = next(value for header, value in part.raw_items() if header.lower() == "content-disposition")
                    name = Parser(policy=policy.default).parsestr(
                        "Content-Disposition: " + raw.encode("ascii", "surrogateescape").decode("utf-8") + "\n\n"
                    ).get_filename() or ""
                files.append((name, payload))
            elif key in ("case_no", "case_type", "note", "role", "batch_id", "batch_name",
                         "archive_name", "excluded") and len(payload) <= (64_000 if key == "excluded" else 12_000):
                form[key] = payload.decode("utf-8")
        return files, form

    @staticmethod
    def client_rejections(form):
        """客户端预检只提供拒收清单，不能声明原件已接收。"""
        entries = json.loads(form.get("excluded", "[]"))
        if not isinstance(entries, list) or len(entries) > 80:
            raise ValueError("invalid_exclusions")
        result = []
        for item in entries:
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("path", "reason")):
                raise ValueError("invalid_exclusion")
            relative = item["path"][-480:].replace("\\", "/")
            result.append((PurePosixPath(relative).name or "无效文件", relative, "上传前排除：" + item["reason"][:80]))
        return result

    def headers_for(self, status, mime, length, cookie=None, disposition=None, cookies=None, *,
                    cache_control="no-store", etag=None, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache_control)
        if etag:
            self.send_header("ETag", etag)
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        values = list(cookies or [])
        if cookie is not None:
            values.insert(0, cookie)
        for value in values:
            self.send_header("Set-Cookie", value)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()

    def bytes(self, value, mime, status=200, cookie=None, cookies=None, headers=None):
        self.headers_for(status, mime, len(value), cookie, cookies=cookies, headers=headers)
        self.wfile.write(value)

    def json(self, value, status=200, cookie=None, cookies=None, headers=None):
        self.bytes(json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8",
                   status, cookie, cookies, headers)


@contextmanager
def single_store(root):
    """Keep a second process from resetting a running job for this database."""
    from errno import EACCES, EAGAIN

    with (root / "service.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (EACCES, EAGAIN):
                port = 5184 if args.acceptance else 5183
                raise SystemExit(f"本地识别 {port} 已在运行。请先停止原来的启动进程再重启。") from None
            raise
        yield


def worker_settings():
    """Worker 数量与单实例 OCR 线程数；可用环境变量限制本机总 CPU 占用。

    默认 2 个 Worker：84 家同机实测识别结束快约 11% 且字段零回退；
    与前端、导出等同机繁忙时可用 BOND_LOCAL_WORKERS=1 回到串行。
    """
    def number(name, default, high):
        try:
            value = int(os.environ.get(name, "") or default)
        except ValueError:
            return default
        return max(1, min(high, value))
    return number("BOND_LOCAL_WORKERS", 2, 4), number("BOND_LOCAL_OCR_THREADS", 2, 8)


def login_limit_settings():
    """登录窗口可在部署环境调整；默认 IP 60 次、单用户名 10 次、60 秒。"""
    def number(name, default, low, high):
        try:
            return max(low, min(high, int(os.environ.get(name, "") or default)))
        except ValueError:
            return default
    return (number("BOND_LOGIN_WINDOW_SECONDS", 60, 10, 3600),
            number("BOND_LOGIN_IP_LIMIT", 60, 1, 1000),
            number("BOND_LOGIN_USER_LIMIT", 10, 1, 100))


def storage_root(configured_root, acceptance, production):
    """Resolve the persistent data root and reject accidental cross-environment paths."""
    root = (Path(configured_root) if configured_root else
            ROOT / ".local" / ("recognition-acceptance" if acceptance else "recognition"))
    if not root.is_absolute():
        if production:
            raise ValueError("生产 BOND_LOCAL_ROOT 必须是绝对路径")
        root = ROOT / root
    root.mkdir(parents=True, exist_ok=True)
    resolved = root.resolve()
    mount_point = getattr(root.lstat(), "st_reparse_tag", 0) == 0xA0000003
    if not resolved.is_relative_to(ROOT / ".local") and not production and not (
            root.is_symlink() or mount_point):
        raise ValueError("非生产识别存储必须位于新版 .local 目录")
    return root


def port_number(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError("端口必须位于 1–65535")
    return port


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--acceptance", action="store_true")
    parser.add_argument("--port", type=port_number)
    parser.add_argument("--root")
    args = parser.parse_args()
    production = os.environ.get("BOND_ENV", "").strip().lower() == "production"
    launch_id = os.environ.get("BOND_LOCAL_LAUNCH_ID", "").strip()
    if not launch_id and not production:
        raise SystemExit("请使用 pnpm local:recognition 启动本地识别")
    launch_id = launch_id or "production-" + uuid.uuid4().hex
    configured_root = args.root or os.environ.get("BOND_LOCAL_ROOT", "").strip()
    root = storage_root(configured_root, args.acceptance, production)
    with single_store(root):
        import fitz
        from numpy import zeros
        try:
            from PIL import Image
        except (ImportError, OSError):
            Image = None

        workers, threads = worker_settings()

        def make_ocr():
            # 延迟初始化：本机 OCR 原生扩展偶发 DLL 故障时仍可启动查看既有档案，
            # 新上传会以 file_ocr_failed 呈现，恢复依赖后重启即可。
            return create_ocr(intra_op_num_threads=threads, inter_op_num_threads=threads)

        try:
            ocr = make_ocr()
            ocr(zeros((80, 160, 3), dtype="uint8"))
        except (ImportError, OSError) as error:
            print(f"OCR 运行时不可用（{type(error).__name__}），仅可查看既有结果。", file=sys.stderr)
            class _UnavailableOCR:
                def __call__(self, *args, **kwargs):
                    raise RuntimeError("ocr_runtime_unavailable")
            ocr = _UnavailableOCR()
        store = cases.Store(root, ocr, ocr_factory=make_ocr)
        if not store.has_account():
            if args.acceptance:
                store.add_account("local-review", "Synthetic-review-5183")
                store.add_account("local-other", "Synthetic-other-5183")
                store.add_account("local-admin", "Synthetic-admin-5183", "admin")
            else:
                print("首次启动。请为本地账号 local-review 设置密码，至少 8 位。", flush=True)
                password = getpass("Local password: ")
                if password != getpass("Repeat local password: "):
                    raise SystemExit("两次密码不一致")
                store.add_account("local-review", password)
        api_port = args.port or port_number(os.environ.get(
            "BOND_API_PORT", 8872 if args.acceptance else 8871))
        frontend_port = port_number(os.environ.get(
            "BOND_FRONTEND_PORT", 5184 if args.acceptance else 5183))
        with LocalServer(("127.0.0.1", api_port), Handler) as server:
            server.store, server.launch_id = store, launch_id
            server.image_decoder = image_decoder_status()
            if server.image_decoder["image_decoder"] != "ok":
                print("图片解码组件不可用（Pillow/cv2）；入口将拒绝启动。", file=sys.stderr)
            try:
                vision = QwenConfig.from_env()
            except ValueError:
                vision = None
                print("视觉模型配置不可用，继续使用本机规则。", file=sys.stderr)
            address_evidence.configure_vision(vision)
            server.sorting = SortingStore(
                store, lambda: create_ocr(intra_op_num_threads=2, inter_op_num_threads=2),
                SortingVision(root / "sorting", vision) if vision else None)
            if os.environ.get("BOND_LOCAL_AGENT_ENABLED") == "1":
                try:
                    agent_vision = QwenConfig.from_env(force=True)
                    if agent_vision:
                        default_timeout = min(agent_vision.timeout, 45.0)
                        agent_timeout = max(1.0, min(60.0, float(
                            os.environ.get("BOND_LOCAL_AGENT_TIMEOUT", str(default_timeout)))))
                        agent_vision = replace(
                            agent_vision, timeout=min(agent_vision.timeout, agent_timeout),
                            max_tokens=min(agent_vision.max_tokens, 1500))
                        calls = max(1, min(8, int(os.environ.get("BOND_LOCAL_AGENT_MAX_CALLS", "4"))))
                        verify_fields = parse_verify_fields(
                            os.environ.get("BOND_VISION_VERIFY_FIELDS")
                            or os.environ.get("BOND_LOCAL_AGENT_VERIFY_FIELDS", ""))
                        store.agents = FieldReviewer(
                            QwenVision(agent_vision), directory=root / "agent-cache",
                            calls=calls, timeout=agent_vision.timeout, verify_fields=verify_fields)
                        suffix = " · 交叉核验 " + str(len(verify_fields)) + " 个字段" if verify_fields else ""
                        print("字段级视觉复核已启用 · 每档最多 " + str(calls) + " 次" + suffix,
                              file=sys.stderr)
                except (ValueError, TypeError):
                    print("字段级视觉复核配置无效，继续纯本地。", file=sys.stderr)
            server.batches = UploadBatchStore(store)
            server.allowed_origins = configured_origins(
                frontend_port,
                production,
                os.environ.get("BOND_FRONTEND_ORIGIN", ""),
                os.environ.get("BOND_FRONTEND_ORIGINS", ""),
            )
            server.frontend_origin = next(iter(sorted(server.allowed_origins)), "")
            print("[origin] policy=" + ("production" if production else "local") +
                  " allowed=" + ",".join(sorted(server.allowed_origins)), file=sys.stderr, flush=True)
            server.cookie_name = "bond_recognition_" + sha256(str(root.resolve()).encode()).hexdigest()[:12]
            server.csrf_cookie_name = "bond_csrf_" + sha256(str(root.resolve()).encode()).hexdigest()[:12]
            server.cookie_secure = (os.environ.get("BOND_COOKIE_SECURE") == "1" or
                                    os.environ.get("BOND_ENV", "").lower() == "production")
            server.trusted_proxies = parse_networks(os.environ.get("BOND_TRUSTED_PROXIES", ""))
            server.login_window, server.login_ip_limit, server.login_user_limit = login_limit_settings()
            store.start_worker(workers)
            smarty_batches.resume_queued(store)
            # The standalone worker owns address leases and waiting states. An API
            # restart must not turn needs_login back into running or supersede items.
            if not address_evidence.external_worker_mode():
                address_evidence.resume_queued(store)
            try:
                server.serve_forever()
            finally:
                store.stop.set()
                store.wake.set()
                server.sorting.worker.shutdown(wait=False, cancel_futures=True)
                address_evidence.SESSION.close()


if __name__ == "__main__":
    try:
        main()
    except (ImportError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        print("本地识别服务无法启动。请核对 Python OCR 依赖、终端权限、端口及本地存储。"
              f" [{type(exc).__name__}]", file=sys.stderr)
        raise SystemExit(1) from None
