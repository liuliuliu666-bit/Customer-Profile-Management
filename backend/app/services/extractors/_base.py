"""旧版证件抽取器共用的候选类型与归一化入口。

从旧 BOND 的 ``extractors/base`` 迁入，只保留证件抽取需要的少量字段映射，
避免运行期依赖旧仓库。``add`` 负责按字段形态归一化后再入候选。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List

from backend.app.services.extractors._normalize import clean_text, normalize_value


@dataclass
class FieldDef:
    kind: str


# 证件和个人字段 -> 归一化形态。键与旧版完全一致，便于原样复用抽取规则。
_KIND: Dict[str, str] = {
    "person.full_name": "person_name",
    "person.last_name": "text",
    "person.first_name": "text",
    "person.middle_name": "text",
    "person.dob": "date",
    "person.id_issue_date": "date",
    "person.id_expiry_date": "date",
    "person.id_number": "id_number",
    "person.id_state": "state",
    "person.id_class": "text",
    "person.sex": "text",
    "person.height": "text",
    "person.weight": "text",
    "person.eyes": "text",
    "person.address": "address",
    "person.document_discriminator": "text",
    "person.id_barcode": "text",
    "witness.full_name": "person_name",
    "witness.last_name": "text",
    "witness.first_name": "text",
    "witness.middle_name": "text",
    "witness.dob": "date",
    "witness.id_number": "id_number",
}
FIELD_MAP = {key: FieldDef(kind) for key, kind in _KIND.items()}


@dataclass
class Candidate:
    field_key: str
    value: str
    raw: str
    confidence: float
    method: str = ""


def add(cands: List[Candidate], key: str, raw: str, confidence: float) -> None:
    field = FIELD_MAP.get(key)
    if field is None or not raw:
        return
    value = normalize_value(field.kind, raw)
    if not value:
        return
    cands.append(Candidate(field_key=key, value=value, raw=clean_text(str(raw))[:400],
                           confidence=round(max(0.05, min(0.99, confidence)), 3)))
