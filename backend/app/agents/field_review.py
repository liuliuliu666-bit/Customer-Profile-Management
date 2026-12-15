"""单档/批量共用的字段级受限视觉补读路由。

只有本地低置信、竞争、冲突或异常日期才触发；每个请求只带一张裁图和一个
字段白名单。Agent 候选先经坐标白名单校验，再进入 field_confidence，仍由
阈值和 8 分差值决定，Agent 本身不写库。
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
from backend.app.services import case_core_fields, field_confidence

TRIGGER = {"low_confidence", "multiple_candidates", "conflict", "ownership_review",
           "subject_mismatch", "unreadable", "unextracted"}
DATE_KEYS = {"officer.id_issue", "officer.id_expire", "person.dob"}
ROUTE_KEYS = DATE_KEYS | {"officer.name", "person.id_number", "person.address", "officer.id_type"}
MAX_REGIONS = 2
DEFAULT_CALLS = 4


class FieldReviewer:
    def __init__(self, vision, *, directory, calls=DEFAULT_CALLS, timeout=6):
        self.agents = agent.ReviewAgents(vision, vision_timeout=timeout)
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.calls = calls

    def run(self, number, originals, docs, texts, fields, *, force=False, ocr_fields=None):
        """返回 (fields, stats, review)；失败只记录状态，不中断识别。"""
        started = time.perf_counter()
        stats = {"eligible": 0, "calls": 0, "cache_hits": 0, "success": 0,
                 "timeout": 0, "unavailable": 0, "improved": [], "elapsed_ms": 0}
        by_id = {doc["id"]: doc for doc in docs}
        strategies = self._strategies(fields, texts, by_id, ocr_fields or {})
        stats["eligible"] = len(strategies)
        for field_key, field, doc, page, region in strategies:
            if stats["calls"] >= self.calls:
                break
            digest = doc.get("digest") or ""
            cache_file = self.directory / f"{digest[:24]}-{field_key.replace('.', '-')}-{page}-{_box_key(region)}.json"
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
                if not candidates:
                    continue
                _save(cache_file, candidates)
            if self._merge(field, candidates):
                stats["improved"].append(field_key)
                stats["success"] += 1
        stats["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        return fields, stats, {"provider": "vision", **stats}

    def _strategies(self, fields, texts, by_id, ocr_fields):
        identity_docs = [doc for doc in by_id.values()
                         if ocr_fields.get(doc["id"]) in ("license", "passport", "license_back")]
        identity_docs.sort(key=lambda doc: len(texts.get(doc["id"], {}).get("rows", [])), reverse=True)
        chosen = []
        per_doc = {}
        for field in fields:
            key = field["key"]
            if key not in ROUTE_KEYS:
                continue
            bad = field.get("status") in TRIGGER
            if key in DATE_KEYS and field.get("value"):
                year = int(field["value"][:4])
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
        approved, held, note = field_confidence.decide(candidates)
        if not approved or note:
            return False
        best = approved[0]
        current = field.get("value") or ""
        if current and _same(current, best["value"], field["key"]):
            for source in field.get("sources") or []:
                if source.get("confidence") is not None:
                    source["confidence"] = min(100, source["confidence"] + 5)
                    source["confidence_reasons"] = [*source.get("confidence_reasons", []), "independent_agent"]
            return True
        field.update(value=best["value"], method="local_agent", status="extracted",
                     sources=[{"document_id": best["doc"]["id"], "page": best["page"],
                               "bbox": best["region"], "confidence": best["score"],
                               "confidence_reasons": [*best["reasons"], "agent"]}])
        return True


def _candidate(key, item):
    evidence = item.evidence[0]
    return {"key": key, "doc": {"id": evidence.document_id}, "value": _normalized(key, item.value),
            "page": evidence.page, "region": evidence.bbox, "score": 88,
            "reasons": ["agent_source", "same_slot", "anchor"], "hard": None}


def _same(left, right, key):
    digits = "".join(ch for ch in right.upper() if ch.isalnum())
    if key.endswith("id_number"):
        return "".join(ch for ch in left.upper() if ch.isalnum()) == digits
    return left.casefold() == right.casefold()


def _valid_value(key, value):
    text = _normalized(key, value)
    if key in DATE_KEYS:
        try:
            date.fromisoformat(text)
            return True
        except ValueError:
            return False
    if key == "officer.id_type":
        return text in ("license", "passport", "驾照", "护照")
    if key == "person.address":
        return bool(re.match(r"^\d", text) and re.search(r"\b[A-Z]{2}\s*\d{5}(?:-\d{4})?$", text.upper()))
    short = {"person.id_number": "id_number"}.get(key)
    return not short or case_core_fields.normal_value(short, text) is not None


def _normalized(key, value):
    text = re.sub(r"\s*\n\s*", ", ", value.strip())
    text = re.sub(r"\s+", " ", text).strip(" ,")
    if key == "person.address":
        text = re.sub(r"\b([A-Z]{2})\s*(\d{5})\d{4}\b", r"\1 \2", text.upper())
        text = re.sub(r"(?<!,)\s+([A-Z]{2}\s+\d{5}(?:-\d{4})?)$", r", \1", text)
        text = re.sub(r"(?<!,)\s+(APT|STE|UNIT)\b", r", \1", text)
        text = re.sub(r",\s*,", ",", text)
        text = re.sub(r"\s*,\s*", ", ", text)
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
    # PyMuPDF 同时支持 PDF 和图片，避�� Agent 路径依赖本机 Pillow DLL。
    import fitz
    with fitz.open(path) as source:
        target = source[page - 1] if Path(name).suffix.lower() == ".pdf" else source[0]
        rect = target.rect
        clip = fitz.Rect(region[0] * rect.width, region[1] * rect.height,
                         region[2] * rect.width, region[3] * rect.height)
        zoom = min(2.0, 1400 / max(1, clip.width), 700 / max(1, clip.height))
        pix = target.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
    data = pix.tobytes("jpeg", jpg_quality=78) if hasattr(pix, "tobytes") else pix.samples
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
