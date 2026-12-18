# -*- coding: utf-8 -*-
"""端到端验证：用真实档案库里的截图跑 sheet_image_classifier。

对每张真实截图调 RapidOCR → classify，打印判定结果与人工核对预期，
全部命中预期输出 PASS。用法（项目根目录）：.venv\\Scripts\\python.exe scripts\\verify_classifier_e2e.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.services import sheet_image_classifier


def make_ocr():
    from backend.app.services.ocr_runtime import create_ocr
    return create_ocr(intra_op_num_threads=2, inter_op_num_threads=2)

# 预期：2026121001 是错位档案（街景列放 Smarty、查重列放街景照片），
# 分类器应如实识别截图真实内容，与列名矛盾即为判定正确。
EXPECTATIONS = {
    "2026121001": {"smarty截图.png": "smarty", "街景截图.png": "smarty",
                   "查重截图.png": "street_view"},
    "2026120801": {" smarty截图.png": "smarty", "街景截图.png": "smarty"},
}


def main():
    root = ROOT / ".local" / "recognition" / "sheet-images"
    ocr = make_ocr()
    if ocr is None:
        print("OCR 不可用（RapidOCR 未安装）")
        return 2
    total, passed = 0, 0
    for case_dir in sorted(root.iterdir()):
        if case_dir.name not in EXPECTATIONS:
            continue
        for filename, expected in EXPECTATIONS[case_dir.name].items():
            path = case_dir / filename.strip()
            if not path.exists():
                print(f"缺失样本：{path}")
                total += 1
                continue
            kind, confidence = sheet_image_classifier.classify(ocr, path.read_bytes())
            ok = kind == expected
            total += 1
            passed += ok
            mark = "PASS" if ok else "FAIL"
            print(f"[{mark}] {case_dir.name}/{path.name} → {kind}（{confidence}），预期 {expected}")
    print(f"\n共 {total} 个样本，命中 {passed} 个")
    return 0 if passed == total and total else 1


if __name__ == "__main__":
    raise SystemExit(main())
