"""档案字段评分的来源元数据，由本地归并器在接受字段后生成。

原件摘要和整份正文指纹只在本机内存去重，API 仅返回本档内的来源编号及质量。
来源质量取决于已验证的正文角色，文件名及 OCR/模型置信度不参与评分。
"""
from hashlib import sha256
import re


def original_keys(documents, rows_by_id, classification):
    """摘要相同或同类材料整份正文稳定重合时，保守地视为同一份佐证。"""
    hashes, fingerprints, result = {}, {}, {}
    for doc in documents:
        doc_id = doc["id"]
        kind = classification.get(doc_id, ("other",))[0]
        text = " ".join(re.findall(r"[^\W_]+", " ".join(row.text.upper() for row in rows_by_id.get(doc_id, []))))
        fingerprint = (kind, sha256(text.encode()).digest()) if len(text) >= 80 else None
        digest = doc.get("digest")
        key = hashes.get(digest) or fingerprints.get(fingerprint) or doc_id
        result[doc_id] = key
        if digest:
            hashes[digest] = key
        if fingerprint:
            fingerprints[fingerprint] = key
    return result


def quality(field, classification, paired):
    """只有已通过归属检验的当前值才调用，主要出处比辅助材料评分高。"""
    def rank(doc_id):
        kind, _, route = classification.get(doc_id, ("other", {}, {}))
        rule = route.get("rule")
        if field.startswith("company.") and rule in ("federal_ein", "company_ca"):
            return "strong"
        if field.startswith(("officer.", "person.")) and (rule in ("driver_ca", "passport_us") or doc_id in paired):
            return "strong"
        if kind == "contact_note":
            return "standard"
        return "weak"
    return rank
