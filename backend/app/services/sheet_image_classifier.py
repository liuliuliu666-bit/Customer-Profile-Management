"""截图 OCR 交叉验证：按截图内容判定业务类别，与表头列位互相核对。

三类截图各有稳定视觉特征：
- smarty: Smarty 地址核验结果页（SMARTY 标志、valid/DPV/rnet 字样）
- street_view: Google 街景（Google 水印、街景 UI、Image capture 字样）
- duplicate_check: 查重站点（目录/公司名列表特征，依赖实际站点文案）

判定结果按 sha256 缓存（同一张图跨行/跨批次只识别一次），放在
classification.json。OCR 不可用时跳过验证（不阻塞入档），只留待确认。
"""
from hashlib import sha256

# 每类特征词（归一小写后子串匹配）；按命中数打分，全部为零则置信度不足。
# 特征词从真实档案截图（2026120801/2026121001）的 OCR 文本校准：
# - smarty 详情页含 "usaddressverification"/"smarty_key"/"delivery_line" 等 JSON 字段；
# - 街景中文界面识别为「google街景」「© google」等；街景照片本身水印文字较少，
#   依赖「街景」字样与拍摄日期。
FEATURES = {
    "smarty": ("smarty", "usaddressverification", "usps", "dpv", "rnet:",
               "smarty_key", "delivery_line", "valid address", "rrdc", "entropy"),
    "street_view": ("街景", "street view", "streetview", "google", "image capture",
                    "look around", "拍摄", "image capture"),
    "duplicate_check": ("sunbiz", "opencorporates", "公司查重", "重名", "法人公司",
                        "search results", "entity name", "registered agent", "officer",
                        "incorporat"),
}
# 分差阈值：最高分领先第二名达到该值才算高置信，否则待确认。
CONFIDENT_MARGIN = 2
MIN_SCORE = 2


def _texts(results):
    """RapidOCR 输出 → 小写文本列表；兼容 (box, text, score) 元组列表。"""
    texts = []
    for item in results or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1]:
            texts.append(str(item[1]).casefold())
    return texts


def classify(ocr, blob):
    """图片字节 → (kind|None, confidence)；kind=None 表示无法判定。

    confidence: "high"（高置信，可直接采信）或 "low"（待人工确认）。
    """
    if ocr is None:
        return None, "low"
    try:
        results, _ = ocr(blob)
    except Exception:            # OCR 偶发崩溃不应阻塞入档
        return None, "low"
    texts = _texts(results)
    if not texts:
        return None, "low"
    joined = " ".join(texts)
    scores = {kind: sum(1 for feature in features if feature in joined)
              for kind, features in FEATURES.items()}
    best = max(scores, key=lambda kind: scores[kind])
    if scores[best] >= MIN_SCORE and scores[best] - second_best(scores, best) >= CONFIDENT_MARGIN:
        return best, "high"
    return None, "low"


def second_best(scores, best):
    others = [score for kind, score in scores.items() if kind != best]
    return max(others) if others else 0


def verify_rows(ocr, rows, cache=None):
    """对解析出的行做交叉验证，把矛盾/缺失写入 row.warnings。

    cache: {sha256: (kind, confidence)}；调用方负责持久化，这里只读写。
    规则：
      - OCR 高置信且与表头一致 → 通过
      - OCR 高置信但与表头矛盾 → 告警「疑似错位」，附 OCR 建议类别
      - OCR 低置信 → 不判，保持表头结果（待第二期后的确认 UI 收口）
    """
    from backend.app.services.company_sheet import image_kind

    for row in rows:
        for kind, (member, blob) in list(row.images.items()):
            digest = row.image_digests.get(kind) or sha256(blob).hexdigest()
            if cache is not None and digest in cache:
                seen_kind, confidence = cache[digest]
            else:
                seen_kind, confidence = classify(ocr, blob)
                if cache is not None:
                    cache[digest] = (seen_kind, confidence)
            if seen_kind and seen_kind != image_kind(kind):
                row.warnings.append(
                    f"{kind} 截图疑似为 {seen_kind} 内容（OCR 交叉验证），请人工核对")
