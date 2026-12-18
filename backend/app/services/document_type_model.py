"""本机文档类型模型：护照二分类。

模型只读取当前页的 OCR 文本和版面特征，导出 ONNX 在本机用 onnxruntime 推理。
模型文件位于被忽略的本地目录（生产为 /srv/models），不包含原始原件或 OCR 文本。
推理异常、模型缺失或置信度不足时返回 None，由现有规则链路继续处理。
"""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata

MODEL_NAME = "passport_classifier.onnx"
MODEL_VERSION = 1
HASH_DIM = 4096
LAYOUT_FEATURES = 10
FEATURE_DIM = HASH_DIM + LAYOUT_FEATURES
LAYOUT_WEIGHT = 0.35
DEFAULT_THRESHOLD = 0.90


def normalize_text(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value or "")).strip().upper()


def row_text(row):
    if hasattr(row, "text"):
        return str(row.text or "")
    if isinstance(row, (list, tuple)) and row:
        return str(row[0] or "")
    return str(row or "")


def _hash_feature(vector, key):
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=8).digest()
    vector[int.from_bytes(digest, "big") % HASH_DIM] += 1.0


def feature_vector(rows):
    """把 OCR 行转换为固定长度向量；训练和推理必须使用同一函数。"""
    import numpy as np

    texts = [text for row in rows if (text := normalize_text(row_text(row)))]
    hashed = np.zeros(HASH_DIM, dtype=np.float32)
    for line in texts:
        tokens = re.findall(r"[A-Z0-9]+", line)
        for token in tokens:
            _hash_feature(hashed, "w:" + token)
            if 2 <= len(token) <= 32:
                bounded = "^" + token + "$"
                for size in (3, 4, 5):
                    for index in range(len(bounded) - size + 1):
                        _hash_feature(hashed, f"c{size}:" + bounded[index:index + size])
        for left, right in zip(tokens, tokens[1:]):
            _hash_feature(hashed, f"b:{left}|{right}")
    hashed = np.log1p(hashed)
    norm = float(np.linalg.norm(hashed))
    if norm:
        hashed /= norm

    full = " ".join(texts)
    nonspace = max(1, sum(not char.isspace() for char in full))
    letters = sum(char.isalpha() for char in full)
    digits = sum(char.isdigit() for char in full)
    top_chars = sum(len(text) for text in texts[:5])
    layout = np.asarray([
        min(len(texts), 20) / 20.0,
        min(len(full), 2000) / 2000.0,
        min(sum(len(text) for text in texts) / max(1, len(texts)), 80) / 80.0,
        min(max((len(text) for text in texts), default=0), 80) / 80.0,
        min(sum(len(text) >= 25 for text in texts), 10) / 10.0,
        min(sum("<" in text for text in texts), 10) / 10.0,
        letters / nonspace,
        digits / nonspace,
        min(sum(len(text) <= 3 for text in texts), 20) / 20.0,
        top_chars / max(1, len(full)),
    ], dtype=np.float32)
    layout_norm = float(np.linalg.norm(layout))
    if layout_norm:
        layout /= layout_norm
    vector = np.concatenate((hashed, layout * LAYOUT_WEIGHT))
    final_norm = float(np.linalg.norm(vector))
    if final_norm:
        vector /= final_norm
    return vector.astype(np.float32, copy=False)


def model_directory(model_dir=None):
    candidates = []
    if model_dir:
        candidates.append(Path(model_dir))
    if configured := os.environ.get("BOND_DOCUMENT_MODEL_DIR"):
        candidates.append(Path(configured))
    candidates.extend((
        Path("/srv/models"),
        Path("/srv/bond-profile-data/models"),
        Path.cwd() / ".local" / "models",
        Path.cwd() / "models",
    ))
    seen = set()
    for directory in candidates:
        try:
            resolved = directory.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        model_path = resolved / MODEL_NAME
        if model_path.is_file() and not model_path.is_symlink():
            return resolved
    return None


@lru_cache(maxsize=4)
def _load_model(model_path):
    import onnxruntime as ort

    path = Path(model_path)
    metadata = {}
    metadata_path = path.with_suffix(".json")
    if metadata_path.is_file() and not metadata_path.is_symlink():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            metadata = {}
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return session, session.get_inputs()[0].name, metadata


def model_status(model_dir=None):
    directory = model_directory(model_dir)
    if directory is None:
        return {"available": False, "model": MODEL_NAME, "feature_dim": FEATURE_DIM}
    try:
        _, _, metadata = _load_model(directory / MODEL_NAME)
    except Exception:
        return {"available": False, "model": MODEL_NAME, "feature_dim": FEATURE_DIM}
    return {"available": True, "model": MODEL_NAME, "feature_dim": FEATURE_DIM,
            "model_version": metadata.get("version", MODEL_VERSION),
            "threshold": metadata.get("threshold", DEFAULT_THRESHOLD)}


def passport_decision(rows, model_dir=None):
    """返回护照模型结论；无模型、无文字或推理异常时返回 None。"""
    if not any(normalize_text(row_text(row)) for row in rows):
        return None
    directory = model_directory(model_dir)
    if directory is None:
        return None
    try:
        import numpy as np
        session, input_name, metadata = _load_model(directory / MODEL_NAME)
        features = feature_vector(rows).reshape(1, FEATURE_DIM).astype(np.float32, copy=False)
        probability = float(np.asarray(session.run(None, {input_name: features})[0]).ravel()[0])
    except Exception:
        return None
    threshold = float(metadata.get("threshold", DEFAULT_THRESHOLD))
    return {
        "probability": probability,
        "threshold": threshold,
        "passport": probability >= threshold,
        "model_version": metadata.get("version", MODEL_VERSION),
    }
