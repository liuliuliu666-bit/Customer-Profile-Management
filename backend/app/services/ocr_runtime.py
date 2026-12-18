"""本地 OCR 运行时适配：优先使用 RapidOCR 3.x / PP-OCRv6，兼容旧版 PP-OCRv4。

旧调用方约定 `ocr(image) -> (hits, elapsed)`，其中 hits 为 `[box, text, score]`。
RapidOCR 3.x 返回 `RapidOCROutput` 对象，这里统一转换为旧协议，避免改动识别、定位和
分拣各层。两种引擎都只使用本地 ONNX 模型，不上传原图或 OCR 文本。
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import time

import numpy as np


def _image_input(image):
    # RapidOCR 3.x 接受 ndarray/bytes/路径；旧调用方还会传 PIL Image（证件名区局部重读）。
    if not isinstance(image, (np.ndarray, bytes, bytearray, str, Path)) and hasattr(image, "convert"):
        return np.asarray(image.convert("RGB"))
    return image


class RapidOCR3Adapter:
    """把 RapidOCR 3.x 的 RapidOCROutput 转成项目既有的 (hits, elapsed) 协议。"""

    def __init__(self, engine):
        self.engine = engine

    def __call__(self, image):
        started = time.perf_counter()
        result = self.engine(_image_input(image))
        elapsed = round(time.perf_counter() - started, 4)
        if result is None:
            return [], elapsed
        boxes = getattr(result, "boxes", None)
        texts = getattr(result, "txts", None)
        scores = getattr(result, "scores", None)
        if boxes is None or texts is None:
            return [], elapsed
        if isinstance(texts, str):
            texts = (texts,)
        if scores is None:
            scores = ()
        elif isinstance(scores, (int, float)):
            scores = (scores,)
        hits = []
        for index, text in enumerate(texts):
            text = str(text or "").strip()
            if not text:
                continue
            box = boxes[index]
            if hasattr(box, "tolist"):
                box = box.tolist()
            score = float(scores[index]) if index < len(scores) else 0.0
            hits.append([box, text, score])
        return hits, elapsed


def create_ocr(*, intra_op_num_threads=-1, inter_op_num_threads=-1, engine=None):
    """创建本地 OCR 引擎；auto 优先 RapidOCR 3.x（PP-OCRv6），否则回退旧版 PP-OCRv4。"""
    selected = (engine or os.environ.get("BOND_OCR_ENGINE", "auto")).strip().lower()
    use_ppocrv6 = selected in ("auto", "rapidocr3", "rapidocr", "ppocrv6")
    if use_ppocrv6 and importlib.util.find_spec("rapidocr") is not None:
        from rapidocr import RapidOCR
        params = {
            "EngineConfig.onnxruntime.intra_op_num_threads": int(intra_op_num_threads),
            "EngineConfig.onnxruntime.inter_op_num_threads": int(inter_op_num_threads),
            "Global.log_level": "error",
        }
        return RapidOCR3Adapter(RapidOCR(params=params))
    if selected not in ("auto", "rapidocr3", "rapidocr", "ppocrv6", "legacy", "rapidocr-onnx", "ppocrv4"):
        raise ValueError(f"未知 OCR 引擎：{selected}")
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR(intra_op_num_threads=intra_op_num_threads, inter_op_num_threads=inter_op_num_threads)
