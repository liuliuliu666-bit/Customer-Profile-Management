"""法人姓名比对，供公司名识别、同名档案核对和 Officers 主体核验共用。

只生成比较用的词序列，不改写持证人原文，也不替代证件归属、任职和公司编号检查。
"""
import re
import unicodedata


def words(value):
    """保留原始词序，去除税务责任人栏角色标记，统一大小写和重音。"""
    text = unicodedata.normalize("NFKD", str(value or "")).upper()
    text = "".join(char for char in text if not unicodedata.combining(char))
    return tuple(word for word in re.findall(r"[A-Z0-9]+", text)
                 if word not in {"SOLE", "MBR", "MEMBER"})


def first_last(tokens):
    """至少需要两个词。首尾分别精确匹配，忽略中间名、缩写及中间词数。"""
    return (tokens[0], tokens[-1]) if len(tokens) >= 2 else ()
