"""公司名称归一化与 OCR 变体合并。

入口是 ``canonical``、``ocr_key``、``equivalent`` 和 ``preferred``。本模块只
生成比较键，不改写原始 OCR 文本；字段展示、来源坐标和人工确认值均继续使用
原件读数。比较时先统一全半角、空白、标点和法定后缀，再用保守的混淆字符映射
识别本机 OCR 常见的 O/0、I/1、RN/M 变体。真实不同的名称不应在此被猜测合并。
"""
from __future__ import annotations

from collections import Counter
import re
import unicodedata


_DASHES = str.maketrans({
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    "－": "-", "﹣": "-",
})
_SUFFIXES = sorted((
    (("L", "L", "L", "P"), "LLLP"), (("LLLP",), "LLLP"),
    (("P", "L", "L", "C"), "PLLC"), (("PLLC",), "PLLC"),
    (("L", "L", "C"), "LLC"), (("LLC",), "LLC"),
    (("L", "L", "P"), "LLP"), (("LLP",), "LLP"),
    (("I", "N", "C"), "INC"), (("INC",), "INC"), (("INCORPORATED",), "INC"),
    (("C", "O", "R", "P"), "CORP"), (("CORP",), "CORP"), (("CORPORATION",), "CORP"),
    (("L", "T", "D"), "LTD"), (("LTD",), "LTD"), (("LIMITED",), "LTD"),
    (("L", "C"), "LC"), (("LC",), "LC"),
    (("P", "C"), "PC"), (("PC",), "PC"),
), key=lambda item: len(item[0]), reverse=True)
_STANDARD_SUFFIX = re.compile(r"(?:^|\s)(?:LLC|PLLC|LLLP|LLP|INC|CORP|LTD|LC|PC)\.?$")


def _tokens(value):
    text = unicodedata.normalize("NFKC", str(value or "")).upper().translate(_DASHES)
    # 撇号常被 OCR 插入或省略；删掉它再按非字母数字切断，避免 O'NEIL/ONEIL
    # 与 L.L.C./LLC 被当成不同主体。
    text = re.sub(r"['’`]", "", text)
    text = text.replace("&", " & ")
    return re.findall(r"[A-Z0-9]+|&", text)


def _parts(value):
    tokens = _tokens(value)
    for suffix_tokens, suffix in _SUFFIXES:
        if len(tokens) > len(suffix_tokens) and tuple(tokens[-len(suffix_tokens):]) == suffix_tokens:
            return tokens[:-len(suffix_tokens)], suffix
    return tokens, ""


def has_legal_suffix(value):
    """判断名称是否含受支持的公司法定后缀，供 OCR 容错入口放宽后缀写法。"""
    base, suffix = _parts(value)
    return bool(base and suffix)


def canonical(value):
    """返回忽略空白、标点和法定后缀写法的精确比较键。"""
    base, suffix = _parts(value)
    return "".join(base) + suffix


def _confusable(key):
    # 只做对称归并，不改展示值。顺序先统一 0/1，再处理 RN 与 M。
    return key.replace("0", "O").replace("1", "I").replace("RN", "M")


def ocr_key(value):
    """返回允许本机常见 OCR 混淆字符变体合并的比较键。"""
    return _confusable(canonical(value))


def key(value):
    """候选分组使用的首选比较键；保留原名由调用方单独输出。"""
    return ocr_key(value)


def equivalent(left, right):
    """判断两个公司名称是否属于同一规范化候选组。"""
    left, right = canonical(left), canonical(right)
    return bool(left and right and (left == right or _confusable(left) == _confusable(right)))


def variant_kind(left, right):
    """说明两个原始值的差异类型，供界面标记“格式变体”或“OCR 变体”。"""
    raw_left = " ".join(unicodedata.normalize("NFKC", str(left or "")).upper().translate(_DASHES).split())
    raw_right = " ".join(unicodedata.normalize("NFKC", str(right or "")).upper().translate(_DASHES).split())
    if raw_left == raw_right:
        return "exact"
    if canonical(left) and canonical(left) == canonical(right):
        return "format_variant"
    if ocr_key(left) and ocr_key(left) == ocr_key(right):
        return "ocr_variant"
    return None


def display(value):
    """把比较键还原成适合人工阅读的标准展示形式，不用于覆盖原件字段。"""
    base, suffix = _parts(value)
    if not base:
        return ""
    text = " ".join(base).replace(" & ", "&")
    return f"{text} {suffix}".strip()


def preferred(values):
    """在一组等价候选里选最稳定展示值：优先多来源、标准后缀且少混淆字符。"""
    items = [str(value).strip() for value in values if str(value).strip()]
    if not items:
        return ""
    counts = Counter(items)
    first_index = {}
    for index, value in enumerate(items):
        first_index.setdefault(value, index)

    def rank(value):
        upper = unicodedata.normalize("NFKC", value).upper().translate(_DASHES).strip()
        standard = bool(_STANDARD_SUFFIX.search(upper))
        base, _ = _parts(value)
        confusing = bool(re.search(r"[01]", "".join(base)))
        return counts[value], standard, not confusing, len(upper), -first_index[value]

    return max(items, key=rank)
