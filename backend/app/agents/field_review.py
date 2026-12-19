"""单档/批量共用的字段级受限视觉补读路由。

默认只对本地低置信、竞争、冲突、缺失或异常日期触发；也可通过环境变量显式
指定高价值字段做模型交叉核验。每个请求只带一张裁图和一个字段白名单，Agent
候选先经格式和坐标白名单校验，再进入 field_confidence 决策，本身不直接写库。
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import date
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import time

from backend.app.agents import recognition as agent
from backend.app.services import case_core_fields, company_name, field_confidence, intake_rules

TRIGGER = {"low_confidence", "multiple_candidates", "conflict", "ownership_review",
           "subject_mismatch", "unreadable", "unextracted"}
IDENTITY_DATE_KEYS = {"officer.id_issue", "officer.id_expire", "person.dob"}
COMPANY_ADDRESS_KEYS = {"company.address", "company.principal_address", "company.mailing_address",
                        "company.registered_agent_address"}
COMPANY_KEYS = {"company.name", "company.ein", "company.state", "company.registration_no",
                "company.filing_date", *COMPANY_ADDRESS_KEYS}
DATE_KEYS = IDENTITY_DATE_KEYS | {"company.filing_date"}
ROUTE_KEYS = DATE_KEYS | {"officer.name", "person.id_number", "person.address", "officer.id_type"} | COMPANY_KEYS
COMPANY_DOC_PRIORITY = {
    "company.name": ("registration", "articles", "statement", "application_notice", "ein_notice"),
    "company.ein": ("ein_notice", "registration", "articles", "statement", "application_notice"),
    "company.state": ("registration", "articles", "statement", "application_notice"),
    "company.registration_no": ("registration", "articles", "statement", "application_notice"),
    "company.filing_date": ("registration", "articles", "statement", "application_notice"),
    "company.address": ("statement", "registration", "articles", "ein_notice"),
    "company.principal_address": ("statement", "registration", "articles", "ein_notice"),
    "company.mailing_address": ("statement", "registration", "articles", "ein_notice"),
    "company.registered_agent_address": ("statement", "registration", "articles", "ein_notice"),
}
COMPANY_DEFAULT_REGIONS = {
    "company.name": (.02, .02, .98, .72),
    "company.ein": (.02, .02, .98, .72),
    "company.state": (.02, .02, .98, .82),
    "company.registration_no": (.02, .02, .98, .82),
    "company.filing_date": (.02, .02, .98, .82),
    "company.address": (.02, .12, .98, .96),
    "company.principal_address": (.02, .12, .98, .96),
    "company.mailing_address": (.02, .12, .98, .96),
    "company.registered_agent_address": (.02, .12, .98, .96),
}
MAX_REGIONS = 2
DEFAULT_CALLS = 4


def parse_verify_fields(value):
    """解析显式交叉核验字段列表，只保留视觉补读允许的字段。"""
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, (list, tuple, set, frozenset)):
        values = value
    else:
        values = ()
    return frozenset(item.strip() for item in values
                     if isinstance(item, str) and item.strip() in ROUTE_KEYS)


class FieldReviewer:
    def __init__(self, vision, *, directory, calls=DEFAULT_CALLS, timeout=6, verify_fields=()):
        self.agents = agent.ReviewAgents(vision, vision_timeout=timeout)
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.calls = calls
        self.verify_fields = parse_verify_fields(verify_fields)
        config = getattr(vision, "config", None)
        model = getattr(config, "model", "")
        endpoint = getattr(config, "endpoint", "")
        namespace = f"{model}|{endpoint}" if model or endpoint else type(vision).__qualname__
        self.cache_namespace = sha256(namespace.encode("utf-8")).hexdigest()[:12]

    def run(self, number, originals, docs, texts, fields, *, force=False, ocr_fields=None):
        """返回 (fields, stats, review)；失败只记录状态，不中断识别。"""
        started = time.perf_counter()
        stats = {"eligible": 0, "calls": 0, "cache_hits": 0, "success": 0,
                 "timeout": 0, "unavailable": 0, "confirmed": 0, "conflicts": 0,
                 "improved": [], "elapsed_ms": 0}
        by_id = {doc["id"]: doc for doc in docs}
        strategies = self._strategies(fields, texts, by_id, ocr_fields or {})
        stats["eligible"] = len(strategies)
        for field_key, field, doc, page, region in strategies:
            if stats["calls"] >= self.calls:
                break
            digest = doc.get("digest") or ""
            allowed_company = _existing_company_candidates(field) if field_key == "company.name" else []
            cache_suffix = ("-" + sha256("\n".join(allowed_company).encode("utf-8")).hexdigest()[:8]) \
                if allowed_company else ""
            cache_file = self.directory / (
                f"{digest[:24]}-{self.cache_namespace}-{field_key.replace('.', '-')}-{page}-{_box_key(region)}{cache_suffix}.json"
            )
            cached = None if force else _load(cache_file)
            if cached is not None:
                stats["cache_hits"] += 1
                candidates = cached
            else:
                try:
                    image = _crop(originals / doc["path"], doc["path"], page, region)
                except (OSError, ValueError, ImportError):
                    stats["unavailable"] += 1
                    continue
                source = agent.Document(doc["id"], originals / doc["path"], len(texts[doc["id"]]["pages"]),
                                        page_number=page, page_image=image, page_region=region)
                context = ()
                if field_key == "officer.id_expire":
                    issue = next((item.get("value") for item in fields if item["key"] == "officer.id_issue"), "")
                    if issue:
                        context = ("The local issue date is " + issue +
                                   ". A US license expiry is normally within 12 years; OCR may misread 2026 as 2046.",)
                elif allowed_company:
                    context = ("Existing local company-name candidates (choose only one of these, merge an OCR variant, "
                               "or return no candidate; do not invent a new name): "
                               + " | ".join(allowed_company[:10]),)
                status, suggested = "unavailable", None
                for _attempt in range(2):
                    if stats["calls"] >= self.calls:
                        break
                    stats["calls"] += 1
                    status, suggested = self.agents.vision.call(
                        agent.VisionRequest(number, (source,), (field_key,), context))
                    stats[status] = stats.get(status, 0) + 1
                    if status == "ok" and suggested:
                        break
                if status != "ok" or not suggested:
                    continue
                candidates = [_candidate(field_key, item) for item in suggested
                              if _valid_value(field_key, item.value)
                              and _valid_evidence(item, doc["id"], page)]
                candidates = _range_adjust(field_key, candidates, fields)
                if allowed_company:
                    candidates = _constrain_company_candidates(candidates, allowed_company)
                if not candidates:
                    continue
                _save(cache_file, candidates)
            outcome = self._merge(field, candidates)
            if outcome == "improved":
                stats["improved"].append(field_key)
                stats["success"] += 1
            elif outcome == "confirmed":
                stats["confirmed"] += 1
                stats["success"] += 1
            elif outcome == "conflict":
                stats["conflicts"] += 1
        stats["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        return fields, stats, {"provider": "vision", **stats}

    def _strategies(self, fields, texts, by_id, ocr_fields):
        identity_docs = [doc for doc in by_id.values()
                         if ocr_fields.get(doc["id"]) in ("license", "passport", "license_back")]
        identity_docs.sort(key=lambda doc: len(texts.get(doc["id"], {}).get("rows", [])), reverse=True)
        company_docs = {}
        for doc in by_id.values():
            kind = ocr_fields.get(doc["id"])
            if kind in intake_rules.CORPORATE:
                company_docs.setdefault(kind, []).append(doc)
        for docs in company_docs.values():
            docs.sort(key=lambda doc: len(texts.get(doc["id"], {}).get("rows", [])), reverse=True)
        chosen = []
        per_doc = {}
        for field in fields:
            key = field["key"]
            if key not in ROUTE_KEYS:
                continue
            bad = field.get("status") in TRIGGER or key in self.verify_fields
            if key in IDENTITY_DATE_KEYS and field.get("value"):
                try:
                    year = int(field["value"][:4])
                except (TypeError, ValueError):
                    year = 0
                bad |= year > 2040 or year < 1950
            if not bad:
                continue
            refs = [s for s in field.get("sources") or [] if s.get("document_id") in by_id]
            if refs:
                source = refs[0]
                doc, page = by_id[source["document_id"]], int(source.get("page") or 1)
                region = tuple(source.get("bbox") or (.05, .12, .95, .54))
                if isinstance(region, list):
                    region = tuple(region)
            elif key in COMPANY_KEYS:
                doc = next((candidate for kind in COMPANY_DOC_PRIORITY.get(key, ())
                            for candidate in company_docs.get(kind, ())), None)
                if doc is None:
                    doc = next((candidate for docs in company_docs.values()
                                for candidate in docs), None)
                if doc is None:
                    continue
                page = 1
                region = COMPANY_DEFAULT_REGIONS[key]
            elif identity_docs:
                doc = identity_docs[0]
                page = 1
                region = (.05, .18, .95, .58)
            else:
                continue
            if per_doc.get(doc["id"], 0) >= MAX_REGIONS:
                continue
            per_doc[doc["id"]] = per_doc.get(doc["id"], 0) + 1
            chosen.append((key, field, doc, page, _expand(region)))
        return chosen

    @staticmethod
    def _merge(field, candidates):
        allowed = _existing_company_candidates(field) if field["key"] == "company.name" else []
        if allowed:
            candidates = _constrain_company_candidates(candidates, allowed)
            if not candidates:
                return None
        approved, held, note = field_confidence.decide(candidates)
        if not approved or note:
            return None
        best = approved[0]
        source = {"document_id": best["doc"]["id"], "page": best["page"],
                  "bbox": best["region"], "confidence": best["score"],
                  "confidence_reasons": [*best["reasons"], "agent"]}
        current = (field.get("value") or "").strip()
        if field["key"] == "company.name" and allowed:
            field["agent_recommendation"] = {
                "value": best["value"], "sources": [source], "score": best["score"],
                "reason": "模型仅从本地候选组内选择，最终写入仍需人工确认",
            }
            for group in field.get("candidate_groups") or []:
                group["agent_recommended"] = company_name.equivalent(group.get("value", ""), best["value"])
            if current and _same(current, best["value"], field["key"]):
                for item in field.get("sources") or []:
                    if item.get("confidence") is not None:
                        item["confidence"] = min(100, item["confidence"] + 5)
                        item["confidence_reasons"] = [*item.get("confidence_reasons", []), "independent_agent"]
                return "confirmed"
            # 模型只给候选排序线索，不把整档主体冲突静默写成已提取值。
            return "conflict"
        if current and _same(current, best["value"], field["key"]):
            for item in field.get("sources") or []:
                if item.get("confidence") is not None:
                    item["confidence"] = min(100, item["confidence"] + 5)
                    item["confidence_reasons"] = [*item.get("confidence_reasons", []), "independent_agent"]
            return "confirmed"
        # 高置信本地公司字段只做交叉核验：模型给不同值时保留本地值并登记未采纳候选，
        # 不把单次外部模型输出静默覆盖进档案。
        if field["key"] in COMPANY_KEYS and current and field.get("status") in ("extracted", "verified"):
            candidate = {"value": best["value"], "rejected": True, "sources": [source]}
            existing = [item for item in field.get("candidates") or []
                        if not _same(str(item.get("value") or ""), candidate["value"], field["key"])]
            existing.append(candidate)
            field["candidates"] = existing[-20:]
            return "conflict"
        field.update(value=best["value"], method="local_agent", status="extracted", sources=[source])
        return "improved"


def _existing_company_candidates(field):
    """提取已存在的公司候选字符串；有多候选或候选组时限制模型不得自由编造。"""
    groups = field.get("candidate_groups") or []
    values = []
    for group in groups:
        values.append(str(group.get("value") or "").strip())
        values.extend(str(variant.get("value") or "").strip() for variant in group.get("variants") or [])
    values.extend(str(item.get("value") or "").strip() for item in field.get("candidates") or [])
    values = list(dict.fromkeys(value for value in values if value))
    if not groups and len(values) <= 1:
        return []
    return values


def _constrain_company_candidates(candidates, allowed):
    matched = []
    for candidate in candidates:
        value = next((item for item in allowed if company_name.equivalent(candidate["value"], item)), None)
        if value is None:
            continue
        matched.append({**candidate, "value": value, "reasons": [*candidate["reasons"], "local_candidate_match"]})
    return matched


def _candidate(key, item):
    evidence = item.evidence[0]
    score = 90 if key in COMPANY_KEYS else 88
    return {"key": key, "doc": {"id": evidence.document_id}, "value": _normalized(key, item.value),
            "page": evidence.page, "region": evidence.bbox, "score": score,
            "reasons": ["agent_source", "same_slot", "anchor"], "hard": None}


def _same(left, right, key):
    if key == "company.name":
        return company_name.equivalent(left, right)
    digits = "".join(ch for ch in right.upper() if ch.isalnum())
    if key.endswith("id_number"):
        return "".join(ch for ch in left.upper() if ch.isalnum()) == digits
    return left.casefold() == right.casefold()


def _valid_value(key, value):
    text = _normalized(key, value)
    if not text:
        return False
    if key in DATE_KEYS:
        try:
            date.fromisoformat(text)
            return True
        except ValueError:
            return False
    if key == "officer.id_type":
        return text in ("license", "passport", "驾照", "护照")
    if key == "company.name":
        return 2 <= len(text) <= 200 and not text.isdigit()
    if key == "company.ein":
        return bool(re.fullmatch(r"\d{2}-\d{7}", text))
    if key == "company.state":
        return text in intake_rules.STATES
    if key == "company.registration_no":
        return case_core_fields.normal_value("registration_no", text) is not None
    if key in COMPANY_ADDRESS_KEYS:
        return bool(case_core_fields.FULL_ADDRESS.fullmatch(text.upper()))
    if key == "person.address":
        return bool(re.match(r"^\d", text) and re.search(r"\b[A-Z]{2}\s*\d{5}(?:-\d{4})?$", text.upper()))
    short = {"person.id_number": "id_number"}.get(key)
    return not short or case_core_fields.normal_value(short, text) is not None


def _normalized(key, value):
    text = re.sub(r"\s*\n\s*", ", ", value.strip())
    text = re.sub(r"\s+", " ", text).strip(" ,")
    if key in COMPANY_ADDRESS_KEYS or key == "person.address":
        text = re.sub(r"\b([A-Z]{2})\s*(\d{5})\d{4}\b", r"\1 \2", text.upper())
        text = re.sub(r"(?<!,)\s+([A-Z]{2}\s+\d{5}(?:-\d{4})?)$", r", \1", text)
        text = re.sub(r"(?<!,)\s+(APT|STE|UNIT)\b", r", \1", text)
        text = re.sub(r",\s*,", r",", text)
        text = re.sub(r"\s*,\s*", ", ", text)
    elif key == "company.name":
        text = re.sub(r"\s+", " ", text).strip(" ,.;")
    elif key == "company.ein":
        digits = re.sub(r"\D", "", text)
        if len(digits) == 9:
            text = digits[:2] + "-" + digits[2:]
    elif key == "company.state":
        state = intake_rules.body(text)
        text = intake_rules.STATE_NAMES.get(state, state)
    elif key == "company.registration_no":
        text = case_core_fields.normal_value("registration_no", text) or text
    elif key == "company.filing_date":
        text = case_core_fields.normal_value("filing_date", text) or text
    return text

def _valid_evidence(candidate, doc_id, page):
    if not candidate.evidence:
        return False
    for evidence in candidate.evidence:
        if evidence.document_id != doc_id or evidence.page != page or not evidence.bbox:
            return False
        left, top, right, bottom = evidence.bbox
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            return False
    return True


def _range_adjust(key, candidates, fields):
    """Agent 也只提供候选：超出证件合理年期的值降为低置信，不静默纠正。"""
    if key not in {"officer.id_issue", "officer.id_expire"}:
        return candidates
    issue = next((item.get("value") for item in fields if item["key"] == "officer.id_issue"), "")
    for candidate in candidates:
        value = candidate["value"]
        bad = False
        if key == "officer.id_expire" and issue:
            try:
                bad = not (0 <= (date.fromisoformat(value) - date.fromisoformat(issue)).days <= 366 * 12)
            except ValueError:
                bad = True
        elif key == "officer.id_issue":
            bad = date.fromisoformat(value).year > date.today().year + 1
        if bad:
            candidate["score"] = 70
            candidate["reasons"].append("date_range_review")
            candidate["hard"] = "identity_date_implausible"
    return candidates


def _expand(region):
    left, top, right, bottom = region
    return max(0.0, left - .04), max(0.0, top - .018), min(1.0, right + .04), min(1.0, bottom + .025)


def _box_key(region):
    return "-".join(str(round(value, 3)) for value in region)


def _crop(path, name, page, region):
    # PyMuPDF 同时支持 PDF 和图片，避免 Agent 路径依赖本机 Pillow DLL。
    import fitz
    with fitz.open(path) as source:
        target = source[page - 1] if Path(name).suffix.lower() == ".pdf" else source[0]
        rect = target.rect
        clip = fitz.Rect(region[0] * rect.width, region[1] * rect.height,
                         region[2] * rect.width, region[3] * rect.height)
        # 视觉模型对低清证件和手机拍图更敏感：裁图在 4 MiB 上限内提高渲染倍率和 JPEG 质量。
        zoom = min(3.0, 1800 / max(1, clip.width), 1000 / max(1, clip.height))
        pix = target.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
    data = pix.tobytes("jpeg", jpg_quality=85) if hasattr(pix, "tobytes") else pix.samples
    if len(data) > 4 * 1024**2:
        raise ValueError("agent_crop_too_large")
    return data


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else None
    except (OSError, ValueError):
        return None


def _save(path, candidates):
    path.write_text(json.dumps(candidates, ensure_ascii=False), encoding="utf-8")
