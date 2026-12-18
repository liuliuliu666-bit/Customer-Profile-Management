"""本地 OCR 运行时适配和 PP-OCRv6 引擎选择回归。"""
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from PIL import Image

from backend.app.services.ocr_runtime import RapidOCR3Adapter, create_ocr


class FakeRapidOCR3:
    calls = []

    def __init__(self, params=None):
        self.params = params
        FakeRapidOCR3.calls.append(params)

    def __call__(self, image):
        return SimpleNamespace(
            boxes=np.array([[[1, 2], [31, 2], [31, 14], [1, 14]]], dtype=np.float32),
            txts=("SYNTHETIC HOLDINGS LLC", "EIN 12-3456789"),
            scores=(0.99, 0.97),
        )


class OCRRuntimeTest(TestCase):
    def test_rapidocr3_adapter_normalizes_output_and_pil_input(self):
        seen = {}

        def engine(image):
            seen["image"] = image
            return SimpleNamespace(
                boxes=np.array([[[1, 2], [31, 2], [31, 14], [1, 14]]], dtype=np.float32),
                txts=("SYNTHETIC HOLDINGS LLC",),
                scores=(0.99,),
            )

        hits, elapsed = RapidOCR3Adapter(engine)(Image.new("RGB", (40, 20), "white"))
        self.assertIsInstance(seen["image"], np.ndarray)
        self.assertEqual(hits[0][1], "SYNTHETIC HOLDINGS LLC")
        self.assertAlmostEqual(hits[0][2], 0.99)
        self.assertEqual(hits[0][0], [[1.0, 2.0], [31.0, 2.0], [31.0, 14.0], [1.0, 14.0]])
        self.assertGreaterEqual(elapsed, 0)

    def test_auto_prefers_rapidocr3_and_passes_onnx_thread_parameters(self):
        module = ModuleType("rapidocr")
        module.RapidOCR = FakeRapidOCR3
        FakeRapidOCR3.calls = []
        with patch("importlib.util.find_spec", return_value=object()), patch.dict(
            "sys.modules", {"rapidocr": module}
        ):
            backend = create_ocr(intra_op_num_threads=2, inter_op_num_threads=3)
        self.assertIsInstance(backend, RapidOCR3Adapter)
        self.assertEqual(FakeRapidOCR3.calls[0]["EngineConfig.onnxruntime.intra_op_num_threads"], 2)
        self.assertEqual(FakeRapidOCR3.calls[0]["EngineConfig.onnxruntime.inter_op_num_threads"], 3)
        self.assertEqual(FakeRapidOCR3.calls[0]["Global.log_level"], "error")

    def test_auto_falls_back_to_legacy_and_rejects_unknown_engine(self):
        module = ModuleType("rapidocr_onnxruntime")
        legacy = object()
        calls = []

        class Legacy:
            def __init__(self, **kwargs):
                calls.append(kwargs)
                self.instance = legacy

        module.RapidOCR = Legacy
        with patch("importlib.util.find_spec", return_value=None), patch.dict(
            "sys.modules", {"rapidocr_onnxruntime": module}
        ):
            backend = create_ocr(intra_op_num_threads=1, inter_op_num_threads=2)
        self.assertIsInstance(backend, Legacy)
        self.assertEqual(calls, [{"intra_op_num_threads": 1, "inter_op_num_threads": 2}])
        with self.assertRaises(ValueError):
            create_ocr(engine="unknown")
