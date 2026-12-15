"""独立受理工作台的本机 HTTP 入口，负责批次、归属复核、核验凭证和目录导出。"""
from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import hashlib
import io
import json
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from backend.app.paths import WORKSPACE as ROOT
from backend.app.services import demo, intake_rules, smarty_rules

STATIC = ROOT / "workbench-ui"
MAX_REQUEST = 96 * 1024 * 1024
MAX_FILES = 80
CASE_TYPES = {"own", "client"}
SMARTY = {"commercial", "mixed", "residential", "missing", "zip", "dpv", "usps"}
IDENTITY = intake_rules.IDENTITY
CHINA_TIME = timezone(timedelta(hours=8))
SAFE_PART = re.compile(r'[^\x00-\x1f<>:"/\\|?*]{1,120}\Z')

EXAMPLE = {
    "EIN-notice.txt": ["INTERNAL REVENUE", "EMPLOYER IDENTIFICATION NUMBER",
                       "00-0000001", "EXAMPLE COAST LLC"],
    "Articles-of-organization.txt": ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                                    "Limited Liability Company Name: EXAMPLE COAST LLC",
                                    "Principal Address: 100 EXAMPLE ST", "EXAMPLE CITY CA 00000",
                                    "Organizer Name: ALEX SAMPLE"],
    "Current-driver-license.txt": ["CALIFORNIA", "DRIVER LICENSE", "LN SAMPLE", "FN ALEX",
                                  "ISS 01/02/2024", "EXP 01/02/2030"],
    "Expired-passport.txt": ["UNITED STATES OF AMERICA", "PASSPORT", "SURNAME SAMPLE", "GIVEN NAMES TAYLOR",
                            "DATE OF ISSUE 01/02/2014", "DATE OF EXPIRY 01/02/2024"],
}
MIXED = {
    **EXAMPLE,
    "Second-EIN-notice.txt": ["INTERNAL REVENUE", "EMPLOYER IDENTIFICATION NUMBER",
                             "00-0000002", "NORTH RIDGE LLC"],
    "Second-articles.txt": ["STATE OF CALIFORNIA", "ARTICLES OF ORGANIZATION",
                           "Limited Liability Company Name: NORTH RIDGE LLC"],
    "Nevada-registration.txt": ["NEVADA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                               "Limited Liability Company Name: MESA SAMPLE LLC"],
    "Conflicting-EIN-first.txt": ["INTERNAL REVENUE", "EMPLOYER IDENTIFICATION NUMBER",
                                  "00-0000003", "CONFLICT SAMPLE LLC"],
    "Conflicting-EIN-second.txt": ["INTERNAL REVENUE", "EMPLOYER IDENTIFICATION NUMBER",
                                   "00-0000004", "CONFLICT SAMPLE LLC"],
    "Conflicting-articles.txt": ["STATE OF CALIFORNIA", "ARTICLES OF ORGANIZATION",
                                "Limited Liability Company Name: CONFLICT SAMPLE LLC"],
    "Excess-term-passport.txt": ["UNITED STATES OF AMERICA", "PASSPORT", "SURNAME SAMPLE", "GIVEN NAMES MORGAN",
                                "DATE OF ISSUE 01/02/2020", "DATE OF EXPIRY 01/03/2030"],
    "Excess-term-license.txt": ["CALIFORNIA", "DRIVER LICENSE", "LN SAMPLE", "FN RILEY",
                               "ISS 01/02/2021", "EXP 01/03/2029"],
    "Illegible-license.txt": ["CALIFORNIA", "DRIVER LICENSE", "LN SAMPLE", "FN JAMIE",
                              "ISS", "EXP 01/NN/2031"],
}


class WorkbenchError(Exception):
    pass


class Store:
    def __init__(self, directory, *, today=None, verification_only=False):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.db = directory / "workbench.sqlite3"
        self.lock = threading.RLock()
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.today = today or (lambda: datetime.now(CHINA_TIME).date())
        self.verification_only = verification_only
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, created TEXT, record TEXT)")
            for key, record in db.execute("SELECT id, record FROM batches").fetchall():
                row = json.loads(record)
                if row["status"] == "scanning":
                    row.update(status="failed", error="scan_interrupted")
                    db.execute("UPDATE batches SET record=? WHERE id=?", (json.dumps(row), key))

    @contextlib.contextmanager
    def connect(self):
        with contextlib.closing(sqlite3.connect(self.db)) as db, db:
            yield db

    def get(self, key):
        with self.connect() as db:
            row = db.execute("SELECT record FROM batches WHERE id=?", (key,)).fetchone()
        if not row:
            raise WorkbenchError("batch_missing")
        return json.loads(row[0])

    def put(self, record):
        with self.connect() as db:
            db.execute("INSERT INTO batches VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET record=excluded.record",
                       (record["id"], record["created"], json.dumps(record, ensure_ascii=False)))

    def list(self):
        with self.connect() as db:
            return [summary(json.loads(row[0])) for row in
                    db.execute("SELECT record FROM batches ORDER BY created DESC, id DESC")]

    def source(self, key):
        return self.directory / "batches" / key / "source"

    def create(self, mode, payload):
        if not isinstance(mode, str) or mode not in {"folder", "example", "mixed", "sample"}:
            raise WorkbenchError("invalid_mode")
        key = uuid.uuid4().hex
        source = self.source(key)
        if mode == "folder":
            name, files = read_upload(payload)
        elif mode == "sample":
            name, files = "", {}
        else:
            name = "910002EXAMPLE COAST LLC" if mode == "example" else "920001SYNTHETIC MIXED"
            materials = EXAMPLE if mode == "example" else MIXED
            files = {Path(filename): "\n".join(lines).encode() for filename, lines in materials.items()}
        source.mkdir(parents=True)
        for relative, contents in files.items():
            file = source / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(contents)
        record = {
            "id": key, "mode": mode, "status": "scanning", "name": name,
            "created": datetime.now(CHINA_TIME).isoformat(timespec="seconds"),
            "documents": [], "groups": {}, "review": {}, "exports": {}, "smarty_history": [],
        }
        self.put(record)
        self.worker.submit(self.recognize, key)
        return summary(record)

    def recognize(self, key):
        record = self.get(key)
        source = self.source(key)
        started = time.monotonic()
        try:
            if record["mode"] == "sample":
                chosen = demo.sample_source().resolve()
                paths = [path for path in chosen.rglob("*") if path.is_file() and not path.is_symlink()
                         and path.resolve().is_relative_to(chosen) and path.suffix.lower() in demo.EXTENSIONS]
                if len(paths) > MAX_FILES:
                    raise WorkbenchError("too_many_files")
                for path in paths:
                    target = source / path.relative_to(chosen)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(path.read_bytes())
                record["name"] = chosen.name
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                docs = demo.scan(source, intake_rules.classify)
            if not docs:
                raise WorkbenchError("no_supported_files")
            record["groups"] = intake_rules.groups_for(docs, self.today())
            record["documents"] = [serialize_doc(doc, source) for doc in docs]
            record.update(status="ready", elapsed=round(time.monotonic() - started, 2))
        except WorkbenchError as exc:
            record.update(status="failed", error=str(exc))
        except Exception:
            record.update(status="failed", error="scan_failed")
        self.put(record)

    def change(self, key, action, body):
        with self.lock:
            record = self.get(key)
            if record["status"] != "ready":
                raise WorkbenchError("batch_not_ready")
            if action == "review":
                self.review(record, body)
            elif action == "smarty":
                scenario = body.get("scenario")
                if scenario not in SMARTY:
                    raise WorkbenchError("invalid_scenario")
                receipt = demo.smarty_receipt(scenario)
                receipt["scenario"] = scenario
                record.setdefault("smarty_history", []).append(receipt)
            elif action == "smartyopen":
                result = self.smarty_open(record, body)
                self.put(record)
                return result
            elif action == "smartyresult":
                self.smarty_result(record, body)
            elif action == "archive":
                self.archive(record, body)
            self.put(record)
            return public(record)

    def smarty_address(self, record, group_id):
        if not isinstance(group_id, str):
            raise WorkbenchError("group_unavailable")
        group = record["groups"].get(group_id, {})
        values = {}
        for document_id in group.get("documents", []):
            doc = get_doc(record, document_id)
            if doc["routing"]["rule"] != "company_ca":
                continue
            address = doc["fields"].get("address")
            parts = smarty_rules.address_parts(address["value"]) if address and address["regions"] else None
            if parts:
                values.setdefault(tuple(parts.values()), (document_id, parts))
        if len(values) != 1:
            raise WorkbenchError("company_address_unavailable")
        doc_id, address = next(iter(values.values()))
        encoded = json.dumps({"group": group_id, "document": doc_id, "address": address}, sort_keys=True).encode()
        return {"document": doc_id, "address": address, "revision": hashlib.sha256(encoded).hexdigest()}

    def smarty_open(self, record, body):
        group_id = body.get("group")
        if record["mode"] in {"example", "mixed"} or body.get("approved") is not True:
            raise WorkbenchError("smarty_approval_required")
        candidate = self.smarty_address(record, group_id)
        if candidate["revision"] != body.get("revision"):
            raise WorkbenchError("smarty_approval_required")
        doc_id, address = candidate["document"], candidate["address"]
        authorization = uuid.uuid4().hex
        attempts = record.setdefault("smarty_requests", {})
        attempts[authorization] = {"document": doc_id, "group": group_id, "address": address,
                                   "opened_at": datetime.now(CHINA_TIME).isoformat(timespec="seconds")}
        return {"url": smarty_rules.prefilled_url(address), "request": authorization}

    def smarty_result(self, record, body):
        request_id = body.get("request")
        if not isinstance(request_id, str):
            raise WorkbenchError("smarty_approval_required")
        request = record.get("smarty_requests", {}).get(request_id)
        if not request or request.get("recorded") or body.get("queried") is not True:
            raise WorkbenchError("smarty_approval_required")
        try:
            query_time = datetime.fromisoformat(body.get("query_time") or "")
            if query_time.tzinfo is None:
                query_time = query_time.replace(tzinfo=CHINA_TIME)
            evaluated = datetime.now(timezone.utc)
            if not datetime.fromisoformat(request["opened_at"]) <= query_time <= evaluated:
                raise ValueError
            result = smarty_rules.evaluate(request["address"], body.get("response"))
        except (TypeError, ValueError):
            raise WorkbenchError("invalid_smarty_result") from None
        result.update(scenario="actual", query_time_utc=query_time.astimezone(timezone.utc).isoformat(),
                      evaluated_at_utc=evaluated.isoformat(), request=request_id,
                      group=request["group"], document=request["document"])
        request["recorded"] = True
        record.setdefault("smarty_history", []).append(result)

    def review(self, record, body):
        doc = get_doc(record, body.get("document"))
        doc_id = doc["id"]
        if doc_id in assigned(record) or any(doc_id in entry["included"] for entry in record["exports"].values()):
            raise WorkbenchError("review_locked")
        operation = body.get("decision")
        if operation == "reset":
            record["review"].pop(doc_id, None)
            return
        reason = body.get("reason")
        if operation not in {"assign", "exclude"} or not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 400:
            raise WorkbenchError("review_reason_required")
        group = body.get("group")
        proof = None
        if operation == "assign":
            if doc["kind"] not in IDENTITY or doc["blocks"] or doc["error"]:
                raise WorkbenchError("assignment_blocked")
            if (not isinstance(group, str) or not record["groups"].get(group, {}).get("ready")
                    or group in record["exports"]):
                raise WorkbenchError("group_unavailable")
            proof_id = body.get("proof_document")
            if proof_id not in record["groups"][group]["documents"]:
                raise WorkbenchError("proof_required")
            source = get_doc(record, proof_id)
            position = body.get("proof_location")
            is_text = Path(source["path"]).suffix.lower() == ".txt"
            if type(position) is not int or not 1 <= position <= source["last_line" if is_text else "page_count"]:
                raise WorkbenchError("proof_required")
            proof = {"document": proof_id, "line" if is_text else "page": position}
        record["review"][doc_id] = {
            "decision": operation, "group": group if operation == "assign" else None,
            "proof": proof,
            "reason": reason.strip(), "at": datetime.now(CHINA_TIME).isoformat(timespec="seconds"),
        }

    def archive(self, record, body):
        group_id = body.get("group")
        if not isinstance(group_id, str) or group_id not in record["groups"]:
            raise WorkbenchError("group_unavailable")
        if group_id in record["exports"]:
            return
        if body.get("confirmed") is not True:
            raise WorkbenchError("approval_required")
        plan = self.plan(record, group_id, body.get("case_type"), body.get("sequence"))
        if body.get("revision") != plan["revision"]:
            raise WorkbenchError("preview_required")
        case_no, members = plan["number"], [item["id"] for item in plan["included"]]
        docs = [restore_doc(get_doc(record, doc_id), self.source(record["id"])) for doc_id in members]
        identity_ids = [doc["id"] for doc in docs if doc["kind"] in IDENTITY]
        destination = self.directory / "archives" / record["id"]
        destination.mkdir(parents=True, exist_ok=True)
        if (destination / case_no).exists():
            manifest = json.loads((destination / case_no / "manifest.json").read_text(encoding="utf-8"))
            if [(entry["id"], entry["sha256"]) for entry in manifest["documents"]] != [
                (document["id"], document["sha256"]) for document in docs
            ] or manifest.get("approval", {}).get("revision") != plan["revision"]:
                raise WorkbenchError("archive_conflict")
        else:
            try:
                receipt = {"revision": plan["revision"], "basis": plan["basis"], "group": group_id,
                           "purpose": "technical_validation" if self.verification_only else "business_confirmation",
                           "business_confirmed": not self.verification_only,
                           "excluded": [{"id": item["id"], "reasons": item["reasons"]} for item in plan["excluded"]],
                           "identity_reviews": {key: record["review"][key] for key in identity_ids},
                           "confirmed_at": datetime.now(CHINA_TIME).isoformat(timespec="seconds")}
                demo.write_archive(destination, case_no, plan["company"], docs,
                                   reviewed_identity_ids=identity_ids, receipt=receipt)
            except ValueError:
                raise WorkbenchError("archive_blocked") from None
        record["exports"][group_id] = {"case_no": case_no, "included": members, "plan": plan,
                                       "at": datetime.now(CHINA_TIME).isoformat()}

    def plan(self, record, group_id, case_type, sequence):
        group = record["groups"].get(group_id)
        if not group:
            raise WorkbenchError("group_unavailable")
        if group_id in record["exports"]:
            return record["exports"][group_id]["plan"]
        if not group["ready"]:
            raise WorkbenchError(group["basis"])
        if not isinstance(case_type, str) or case_type not in CASE_TYPES:
            raise WorkbenchError("approval_required")
        if sequence and (not isinstance(sequence, str) or not re.fullmatch(r"[0-9]{1,20}", sequence)):
            raise WorkbenchError("case_number_required")
        if not sequence and needs_sequence(record):
            raise WorkbenchError("case_number_required")
        case_no = demo.case_number(sequence or record["name"], case_type)
        if any(case_no == exported["case_no"] for exported in record["exports"].values()):
            raise WorkbenchError("archive_conflict")
        other_groups = assigned(record)
        included, excluded = [], []
        for doc in record["documents"]:
            doc_id = doc["id"]
            state = record["review"].get(doc_id, {})
            attach = state.get("decision") == "assign" and state.get("group") == group_id
            linked_elsewhere = (state.get("group") or other_groups.get(doc_id)) not in {None, group_id}
            reasons = [*doc["blocks"]]
            if doc["routing"].get("reason") == "state_unsupported":
                reasons.append("state_unsupported")
            if attach:
                issue = doc["fields"].get("issue", {}).get("value", "")
                expiry = doc["fields"].get("expiry", {}).get("value", "")
                reasons = demo.date_blocks(doc["kind"], issue, expiry, self.today())
            if doc["error"]:
                reasons.append("no_usable_text")
            item = {"id": doc_id, "name": Path(doc["path"]).name}
            if not reasons and (doc_id in group["documents"] or attach):
                item.update(file=demo.stored_document_name({**doc, "path": Path(doc["path"])}),
                            sha256=doc["sha256"])
                included.append(item)
            else:
                if state.get("decision") == "exclude":
                    reasons.append("excluded_by_reviewer")
                elif linked_elsewhere:
                    reasons.append("different_group")
                if not reasons:
                    candidate = next((g for g in record["groups"].values() if doc_id in g["candidates"]), None)
                    reasons.append(candidate["basis"] if candidate and not candidate["ready"] else (
                        doc["routing"]["reason"] if doc["routing"].get("rule") == "manual" else "ownership_pending"
                    ))
                excluded.append({**item, "reasons": reasons})
        plan = {"group": group_id, "number": case_no, "company": group["name"], "basis": group["basis"],
                "included": included, "excluded": excluded}
        encoded = json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()
        plan["revision"] = hashlib.sha256(encoded).hexdigest()
        return plan


def read_upload(payload):
    raw = payload.get("files")
    name = payload.get("name")
    if not isinstance(name, str) or not valid_part(name) or not isinstance(raw, list) or not 1 <= len(raw) <= MAX_FILES:
        raise WorkbenchError("invalid_upload")
    result, used = {}, set()
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise WorkbenchError("invalid_upload")
        parts = entry["path"].split("/")
        if len(parts) > 8 or not all(valid_part(part) for part in parts):
            raise WorkbenchError("invalid_upload")
        relative = Path(*parts)
        if relative.suffix.lower() not in demo.EXTENSIONS or not isinstance(entry.get("data"), str):
            raise WorkbenchError("invalid_upload")
        folded = str(relative).casefold()
        if folded in used:
            raise WorkbenchError("invalid_upload")
        try:
            result[relative] = base64.b64decode(entry["data"], validate=True)
        except (ValueError, binascii.Error):
            raise WorkbenchError("invalid_upload") from None
        used.add(folded)
    return name, result


def valid_part(part):
    return bool(SAFE_PART.fullmatch(part)) and part == part.strip(" .") and not Path(part).is_reserved()


def get_doc(record, doc_id):
    for doc in record["documents"]:
        if doc["id"] == doc_id:
            return doc
    raise WorkbenchError("document_missing")


def serialize_doc(doc, source):
    return {**doc, "path": doc["path"].relative_to(source).as_posix(), "fields": {
        key: {"value": value, "regions": [{"text": row.text, "page": row.page, "location": row.location}
                                         for row in rows]}
        for key, (value, rows) in doc["fields"].items()
    }}


def restore_doc(doc, source):
    return {**doc, "path": source / doc["path"], "fields": {
        key: (field["value"], [to_region(row) for row in field["regions"]]) for key, field in doc["fields"].items()
    }}


def to_region(row):
    location = row["location"]
    return demo.Region(row["text"], row["page"], tuple(location) if isinstance(location, list) else location)


def assigned(record):
    return {doc_id: group_id for group_id, group in record["groups"].items() for doc_id in group["documents"]}


def pending(record):
    automatic = assigned(record)
    return [doc["id"] for doc in record["documents"] if doc["id"] not in automatic and doc["id"] not in record["review"]]


def needs_sequence(record):
    return not demo.case_number(record["name"], "own") or sum(g["ready"] for g in record["groups"].values()) > 1


def summary(record):
    return {key: record.get(key) for key in ("id", "mode", "created", "status", "elapsed", "error")} | {
        "count": len(record["documents"]), "pending": len(pending(record)), "archived": len(record["exports"])}


def public(record):
    automatic = assigned(record)
    docs = []
    for doc in record["documents"]:
        state = record["review"].get(doc["id"])
        docs.append({"id": doc["id"], "kind": doc["kind"], "format": Path(doc["path"]).suffix.lower()[1:],
                     "error": bool(doc["error"]), "blocks": doc["blocks"],
                     "routing": doc["routing"] or intake_rules.DEFAULT_ASSESSMENT,
                     "fields": {key: len(item["regions"]) for key, item in doc["fields"].items()},
                     "assignment": automatic.get(doc["id"]), "review": state["decision"] if state else None})
    groups = []
    for key, group in record["groups"].items():
        members = group["documents"] + [doc_id for doc_id, state in record["review"].items()
                                       if state["decision"] == "assign" and state["group"] == key]
        export = record["exports"].get(key)
        groups.append({"id": key, "documents": members, "candidates": group["candidates"],
                       "basis": group["basis"], "ready": group["ready"], "state": group["state"],
                       "archived": bool(export), "case_no": export["case_no"] if export else None})
    checks = record.get("smarty_history", [])
    latest = checks[-1] if checks else record.get("smarty")
    if latest:
        latest = {key: value for key, value in latest.items() if key != "provider_evidence"}
    return {**summary(record), "documents": docs, "groups": groups,
            "has_sequence": not needs_sequence(record),
            "smarty": latest,
            "smarty_requests": [{"id": key, "group": value["group"], "opened_at": value["opened_at"]}
                                for key, value in record.get("smarty_requests", {}).items()
                                if not value.get("recorded")],
            "smarty_history": [{"scenario": receipt["scenario"], "decision": receipt["decision"],
                                "evaluated_at_utc": receipt["evaluated_at_utc"]} for receipt in reversed(checks)]}


def reveal_doc(record, doc_id):
    doc = get_doc(record, doc_id)
    fields = {key: {"value": value["value"], "regions": [
        {"page": row["page"], "location": row["location"]} for row in value["regions"]
    ]} for key, value in doc["fields"].items()}
    return {"name": Path(doc["path"]).name, "fields": fields, "review": record["review"].get(doc_id)}


def reveal_group(store, record, group_id):
    if group_id not in record["groups"]:
        raise WorkbenchError("group_unavailable")
    name = record["groups"][group_id]["name"]
    export = record["exports"].get(group_id)
    output_path = str(store.directory / "archives" / record["id"] / export["case_no"]) if export else None
    return {"name": name, "output_path": output_path, "numbers": {
        key: demo.case_number(record["name"], key) if not needs_sequence(record) else None for key in sorted(CASE_TYPES)
    }}


def original(path, page_number):
    from PIL import Image, ImageOps

    suffix = path.suffix.lower()
    if suffix == ".txt":
        lines = demo.read_regions(path, None)
        return {"page": 1, "pages": 1, "lines": [[line.location, line.text] for line in lines[:1000]]}
    if suffix == ".pdf":
        import fitz

        with fitz.open(path) as pdf:
            if not 1 <= page_number <= len(pdf):
                raise WorkbenchError("invalid_page")
            pix = pdf[page_number - 1].get_pixmap(matrix=fitz.Matrix(1, 1), alpha=False)
            picture = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            pages = len(pdf)
    else:
        with Image.open(path) as image:
            picture = ImageOps.exif_transpose(image).convert("RGB")
        pages = 1
    picture.thumbnail((1500, 1600))
    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG", quality=85)
    return {"page": page_number, "pages": pages, "image": base64.b64encode(buffer.getvalue()).decode("ascii")}


class Handler(BaseHTTPRequestHandler):
    server_version = "BondWorkbench"
    error_content_type = "application/json"
    store: Store

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        expected = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != expected:
            self.send_json({"error": "local_host_only"}, HTTPStatus.FORBIDDEN)
            return
        if self.command == "POST" and self.headers.get("Origin") != f"http://{expected}":
            self.send_json({"error": "invalid_origin"}, HTTPStatus.FORBIDDEN)
            return
        try:
            self.route()
        except WorkbenchError as exc:
            status = HTTPStatus.NOT_FOUND if str(exc) in {"batch_missing", "document_missing", "not_found"} else HTTPStatus.BAD_REQUEST
            self.send_json({"error": str(exc)}, status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self.send_json({"error": "operation_failed"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def route(self):
        url = urlsplit(self.path)
        path = url.path
        if self.command == "GET":
            assets = {"/": ("index.html", "text/html; charset=utf-8"),
                      "/app.css": ("app.css", "text/css; charset=utf-8"),
                      "/app.js": ("app.js", "text/javascript; charset=utf-8")}
            if path in assets:
                filename, mime = assets[path]
                self.send_bytes((STATIC / filename).read_bytes(), mime)
                return
            if path == "/api/batches":
                self.send_json(self.store.list())
                return
        if path == "/api/batches" and self.command == "POST":
            body = self.payload()
            self.send_json(self.store.create(body.get("mode"), body), HTTPStatus.ACCEPTED)
            return
        match = re.fullmatch(r"/api/batches/([a-f0-9]{32})(?:/([a-z]+))?", path)
        if not match:
            raise WorkbenchError("not_found")
        batch_id, action = match.groups()
        if self.command == "POST" and action in {"review", "archive", "smarty", "smartyopen", "smartyresult"}:
            self.send_json(self.store.change(batch_id, action, self.payload()))
            return
        if self.command != "GET":
            raise WorkbenchError("not_found")
        record = self.store.get(batch_id)
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        if not action:
            self.send_json(public(record))
        elif action == "document":
            self.send_json(reveal_doc(record, params.get("id")))
        elif action == "group":
            self.send_json(reveal_group(self.store, record, params.get("id")))
        elif action == "plan":
            self.send_json(self.store.plan(record, params.get("id"), params.get("type"), params.get("sequence")))
        elif action == "receipt":
            history = record.get("smarty_history", [])
            if not history:
                raise WorkbenchError("not_found")
            self.send_json(history[-1])
        elif action == "smartyaddress":
            self.send_json(self.store.smarty_address(record, params.get("id")))
        elif action == "original":
            doc = get_doc(record, params.get("id"))
            page = params.get("page", "1")
            if not re.fullmatch(r"[1-9][0-9]{0,4}", page):
                raise WorkbenchError("invalid_page")
            self.send_json(original(self.store.source(batch_id) / doc["path"], int(page)))
        elif action == "crop":
            doc = get_doc(record, params.get("id"))
            field = doc["fields"].get(params.get("field"))
            index = params.get("index", "0")
            if not field or not re.fullmatch(r"[0-9]{1,3}", index) or int(index) >= len(field["regions"]):
                raise WorkbenchError("not_found")
            row = to_region(field["regions"][int(index)])
            if isinstance(row.location, int):
                self.send_json({"line": row.location, "text": row.text})
            else:
                buffer = io.BytesIO()
                demo.evidence_image(self.store.source(batch_id) / doc["path"], row).save(buffer, format="PNG")
                self.send_bytes(buffer.getvalue(), "image/png")
        else:
            raise WorkbenchError("not_found")

    def payload(self):
        length = self.headers.get("Content-Length", "")
        if self.headers.get_content_type() != "application/json" or not re.fullmatch(r"[0-9]{1,9}", length):
            raise WorkbenchError("invalid_request")
        if not 0 < int(length) <= MAX_REQUEST:
            raise WorkbenchError("upload_size_limit")
        try:
            payload = json.loads(self.rfile.read(int(length)))
        except (UnicodeError, ValueError):
            raise WorkbenchError("invalid_request") from None
        if not isinstance(payload, dict):
            raise WorkbenchError("invalid_request")
        return payload

    def send_json(self, payload, status=HTTPStatus.OK):
        self.send_bytes(json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def send_bytes(self, body, mime, status=HTTPStatus.OK):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)


def make_server(store, port):
    handler = type("WorkbenchHandler", (Handler,), {"store": store})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main():
    parser = argparse.ArgumentParser(description="Run the local BOND intake workbench")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--seed-example", action="store_true")
    args = parser.parse_args()
    with make_server(None, args.port) as server:
        store = Store(demo.local_directory("intake"))
        server.RequestHandlerClass.store = store
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        if args.seed_example and not store.list():
            store.create("example", {})
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            store.worker.shutdown(wait=True)


if __name__ == "__main__":
    main()
