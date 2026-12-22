"""字段候选评分与阈值决策。

候选只在本轮内存中存在：生成阶段保留来源、坐标和分项原因，评分后再决定
自动采纳或复核。阈值集中在此处，便于用真实批次校准；真实 OCR 正文不落库。
"""
from __future__ import annotations

from collections import defaultdict
from difflib import SequenceMatcher
import re

from backend.app.services import company_name
from backend.app.services.extractors import _normalize

# 初始阈值：人员核心与标识最严，辅助体貌次之。实测调整只改这里。
THRESHOLDS = {
    "company": 90, "ein": 90, "registration_no": 88, "filing_date": 88,
    "principal_address": 82, "mailing_address": 82, "registered_agent_address": 82,
    "email": 88, "phone": 88,
    "dob": 88, "id_number": 88, "person_address": 88, "holder": 88, "issue": 88, "expiry": 88,
    "height": 80, "weight": 80, "eyes": 80,
}
# 第一名至少领先第二名 8 分，避免“看起来都对”的候选被静默选一。
MIN_MARGIN = 8
# 跨来源同值印证加分：第二份 +5，第三份起每份 +2，合计封顶 20。
SUPPORT_POINTS = (0, 5, 7, 9, 11, 13, 15, 17, 19, 20)
COMPANY_ADDRESS_KEYS = {
    "address", "principal_address", "mailing_address", "registered_agent_address",
}

REASONS = {
    "strong_source": "明确栏位或强来源",
    "same_slot": "值与标签同栏且坐标接近",
    "anchor": "与唯一公司主体锚点一致",
    "independent": "独立来源同值印证",
    "label_blur": "标签模糊",
    "far": "值与标签距离较远",
    "ocr_repair": "含 OCR 纠正",
    "directory_only": "仅目录名提示",
    "low": "候选分低于字段阈值",
    "margin": "第一、第二候选分差不足",
    "hard": "候选硬失败",
    "document_subject_conflict": "同一文件内部存在多个主体候选",
    "company_identity_conflict": "主体文件与法人信息不一致",
    "cross_document_subject_conflict": "不同文件给出的规范化公司名不一致",
    "registry_conflict": "登记号或登记州形成互斥锚点",
    "ein_conflict": "不同税号信形成互斥主体锚点",
    "subject_mismatch": "候选与已确定主体不一致",
    "subject_block": "固定通知或登记栏中的明确主体值",
}


def threshold(key):
    return THRESHOLDS.get(key, 88)


def candidate(doc, value, refs, *, source=80, same_slot=False, anchor=False, subject_block=False,
              label_blur=False, far=False, repaired=False, hard=None):
    """生成一个带分项原因的候选；硬失败仍保留以便界面解释。"""
    score = source
    reasons = ["strong_source" if source >= 80 else "directory_only"]
    if same_slot:
        score += 8
        reasons.append("same_slot")
    if subject_block:
        score += 10
        reasons.append("subject_block")
    if anchor:
        score += 10
        reasons.append("anchor")
    if label_blur:
        score -= 10
        reasons.append("label_blur")
    if far:
        score -= 8
        reasons.append("far")
    if repaired:
        score -= 10
        reasons.append("ocr_repair")
    if hard and hard not in reasons:
        reasons.append(hard)
    return {"doc": doc, "value": value, "refs": refs, "score": max(0, min(100, score)),
            "reasons": reasons, "hard": hard}


def add_independent_support(candidates):
    """按独立文档/原件为同值候选加分；重复行不计，同一原件双引擎不重复。"""
    for group in _groups([item for item in candidates if not item["hard"]]):
        docs = {candidate["doc"].get("digest") or candidate["doc"]["id"] for candidate in group}
        points = SUPPORT_POINTS[min(max(0, len(docs) - 1), len(SUPPORT_POINTS) - 1)]
        if not points:
            continue
        for candidate in group:
            candidate["score"] = min(100, candidate["score"] + points)
            candidate["reasons"].append("independent")


def decide(candidates):
    """返回 (accepted, blocked, note)；并列/差值不足均留复核。"""
    if not candidates:
        return [], [], None
    ordered = sorted(candidates, key=lambda item: item["score"], reverse=True)
    viable = [item for item in ordered if not item["hard"]]
    if not viable:
        return [], ordered, REASONS["hard"]
    top = viable[0]
    key = top["key"]
    if top["score"] < threshold(key):
        return [], ordered, REASONS["low"]
    competing = next((item for item in viable[1:] if not equivalent(key, item["value"], top["value"])), None)
    if competing and top["score"] - competing["score"] < MIN_MARGIN:
        return [], ordered, REASONS["margin"]
    accepted = [item for item in viable if equivalent(key, item["value"], top["value"])]
    blocked = [item for item in ordered if item not in accepted]
    return accepted, blocked, None


def _groups(candidates):
    grouped = []
    for item in candidates:
        group = next((group for group in grouped
                      if equivalent(item["key"], item["value"], group[0]["value"])), None)
        if group is None:
            grouped.append([item])
        else:
            group.append(item)
    return grouped


def _value_key(value, key):
    text = "".join(ch for ch in value.upper() if ch.isalnum()) if key in {
        "company", "ein", "registration_no", "id_number", "email", "phone"
    } else value.casefold()
    if key == "id_number" and text.isdigit():
        text = text.lstrip("0") or "0"
    if key == "id_number" and text.startswith("LN") and text[2:].isdigit():
        text = text[2:]
    return text


def equivalent(key, left, right):
    if key == "company":
        return company_name.equivalent(left, right)
    if _value_key(left, key) == _value_key(right, key):
        return True
    if key in COMPANY_ADDRESS_KEYS:
        first, second = _normalize.address_parts(left), _normalize.address_parts(right)
        # 公司地址必须逐组件完整一致；只合并标点、套间别名、州名/州码和 ZIP+4 写法。
        required = ("street", "city", "state", "zip")
        if any(not first[item] or not second[item] for item in required):
            return False
        first_identity = (
            " ".join(first["street"].split()),
            tuple(first["units"]),
            " ".join(first["city"].split()),
            first["state"],
            _normalize.normalize_zip(first["zip"]),
        )
        second_identity = (
            " ".join(second["street"].split()),
            tuple(second["units"]),
            " ".join(second["city"].split()),
            second["state"],
            _normalize.normalize_zip(second["zip"]),
        )
        return first_identity == second_identity
    if key == "person_address":
        first, second = _normalize.address_parts(left), _normalize.address_parts(right)
        def street_key(value):
            value = re.sub(r"^\s*\d+", "", value.upper())
            value = re.sub(r"^\s*[NSEW]\b", "", value)
            return " ".join(re.findall(r"[A-Z]+", value))
        first_street, second_street = street_key(first["street"]), street_key(second["street"])
        if (_normalize.normalize_zip(first["zip"]) != _normalize.normalize_zip(second["zip"])
                or first["state"] != second["state"]
                or SequenceMatcher(None, first_street, second_street).ratio() < .86):
            return False
        first_no = re.sub(r"\D", "", _normalize._street_number(first["street"]))
        second_no = re.sub(r"\D", "", _normalize._street_number(second["street"]))
        # 部分州证件把门牌首字 8 与街道名粘连，另一种读法会少一位。只允许这种一位前缀差异。
        return (first_no == second_no or first_no == "8" + second_no or second_no == "8" + first_no
                or (first_no == "8" and len(second_no) >= 4)
                or (second_no == "8" and len(first_no) >= 4))
    return False


def public(item):
    """输出给字段 sources 的分项依据，不包含 OCR 原文。"""
    return {"confidence": item["score"], "confidence_reasons": list(item["reasons"])}
