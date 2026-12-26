"""本机人物照片分类和同批证件照比对。仅保存结论和位置，特征留在内存。"""
import json
import os
import re
from functools import lru_cache
from pathlib import Path

IMAGE_TYPES = {".jpg", ".jpeg", ".jfif", ".jpe", ".png", ".webp", ".bmp", ".tif", ".tiff"}
MIN_SCORE = 0.60
MIN_MARGIN = 0.12
FACE_DETECTOR_MODEL = "face_detection_yunet_2023mar.onnx"
FACE_AREA_RATIO = .04
PORTRAIT_FACE_AREA_RATIO = .015
PORTRAIT_LABEL = re.compile(r"法人照片|人像|证件照|照片|photo_|selfie", re.I)
# 照片背景、水印可以带少量文字；出现整份证件或业务表单的证据时仍让正文规则优先。
DOCUMENT_TEXT = re.compile(
    r"\b(?:INVOICE|RECEIPT|STATEMENT|AGREEMENT|CONTRACT|CERTIFICATE|APPLICATION|"
    r"EMPLOYER\s+IDENTIFICATION|SOCIAL\s+SECURITY|ACCOUNT\s+NUMBER|POLICY|"
    r"TAX\s+RETURN|W-?2|1040|EIN|SSN|MRZ)\b", re.I)


def _model_directory(model_dir=None):
    """返回本机 YuNet 模型目录；未部署时由 Haar 级联兜底。"""
    candidates = []
    if model_dir:
        candidates.append(Path(model_dir))
    if configured := os.environ.get("BOND_FACE_MODELS"):
        candidates.append(Path(configured))
    cwd = Path.cwd()
    candidates.extend((cwd / ".local" / "face-models", cwd / "face-models"))
    for directory in candidates:
        detector = directory / FACE_DETECTOR_MODEL
        if detector.is_file() and not detector.is_symlink():
            return directory
    return None


def _dominant_faces(image, boxes):
    """只保留占画面明显比例的近景脸，避免街景小人脸触发人物照片。"""
    height, width = image.shape[:2]
    area = max(1, width * height)
    result = []
    for box in boxes:
        x, y, face_width, face_height = [float(value) for value in box[:4]]
        if min(face_width, face_height) < 24 or face_width * face_height < area * FACE_AREA_RATIO:
            continue
        result.append((max(0.0, x), max(0.0, y), face_width, face_height))
    return result


def _rotate_image(image, rotation):
    import numpy as np
    return np.ascontiguousarray(np.rot90(image, rotation))


def _portrait_candidates(candidates, width, height):
    """保留近景规则。竖版半身照仅放宽高置信居中单脸，边缘第二人也参与合照排除。"""
    area = width * height
    close = [face for face in candidates if face[2] * face[3] >= area * FACE_AREA_RATIO]
    if close or height <= width or len(candidates) != 1:
        return close
    x, y, w, h, confidence = candidates[0]
    if (confidence >= .90 and .25 <= (x + w / 2) / width <= .75
            and .15 <= (y + h / 2) / height <= .60):
        return candidates
    return []


def _yunet_dominant_faces(cv, image, directory):
    """优先按 YuNet 置信度选择方向，再以主脸数量和面积打破同分。"""
    detector = cv.FaceDetectorYN.create(
        str(directory / FACE_DETECTOR_MODEL), "", (320, 320), .65, .3, 5000)
    bgr = cv.cvtColor(image, cv.COLOR_RGB2BGR)
    height, width = bgr.shape[:2]
    area = max(1, width * height)
    best = []
    best_score = None
    for rotation in range(4):
        rotated = _rotate_image(bgr, rotation)
        height, width = rotated.shape[:2]
        detector.setInputSize((width, height))
        try:
            _, faces = detector.detect(rotated)
        except Exception:
            continue
        if faces is None or not len(faces):
            continue
        candidates = []
        for item in faces:
            x, y, face_width, face_height = [float(value) for value in item[:4]]
            confidence = float(item[-1])
            if min(face_width, face_height) < 24 or face_width * face_height < area * PORTRAIT_FACE_AREA_RATIO:
                continue
            candidates.append((max(0.0, x), max(0.0, y), face_width, face_height, confidence))
        if not candidates:
            continue
        boxes = _merge_overlapping_faces([item[:4] for item in candidates])
        if len(boxes) != len(candidates):
            merged = []
            for box in boxes:
                confidence = max((item[4] for item in candidates
                                  if _face_iou(box, item[:4]) >= .95), default=.0)
                merged.append((*box, confidence))
            candidates = merged
        candidates = _portrait_candidates(candidates, width, height)
        if not candidates:
            continue
        max_confidence = max(item[4] for item in candidates)
        max_area = max(item[2] * item[3] for item in candidates)
        score = (max_confidence, len(candidates), max_area, -rotation)
        if best_score is None or score > best_score:
            best = [item[:4] for item in candidates]
            best_score = score
    return best


def _face_iou(left, right):
    ax, ay, aw, ah = left
    bx, by, bw, bh = right
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    overlap = max(0, x2 - x1) * max(0, y2 - y1)
    union = aw * ah + bw * bh - overlap
    return overlap / union if overlap and union else 0.0


def _merge_overlapping_faces(faces, threshold=.35):
    """合并同一张脸在相邻尺度产生的重复框，保留面积更大的框。"""
    kept = []
    for face in sorted(faces, key=lambda item: item[2] * item[3], reverse=True):
        if any(_face_iou(face, other) >= threshold for other in kept):
            continue
        kept.append(face)
    return kept


def _prefer_single_eye_verified_face(faces, eye_counts):
    """同一朝向多个人脸框时，只保留唯一有眼部证据的主脸；真合照仍返回多个。"""
    if len(faces) <= 1:
        return faces
    verified = [face for face, count in zip(faces, eye_counts) if count >= 1]
    return verified if len(verified) == 1 else faces


def _face_eye_count(gray, face, eyes):
    x, y, width, height = (int(round(value)) for value in face)
    crop = gray[max(0, y):max(0, y + int(height * .62)), max(0, x):max(0, x + width)]
    if crop.size == 0:
        return 0
    minimum = max(12, int(width * .08))
    return len(eyes.detectMultiScale(crop, scaleFactor=1.08, minNeighbors=4, minSize=(minimum, minimum)))


def _detect_haar_faces(classifier, gray):
    """使用较细步长保留小尺寸/斜向人像，尺寸占比仍由主脸过滤兜底。"""
    return classifier.detectMultiScale(gray, scaleFactor=1.05, minNeighbors=4, minSize=(24, 24))


def _haar_dominant_faces(cv, image):
    gray = cv.cvtColor(image, cv.COLOR_RGB2GRAY)
    classifier = cv.CascadeClassifier(str(Path(cv.data.haarcascades) / "haarcascade_frontalface_default.xml"))
    if classifier.empty():
        return []
    eyes = cv.CascadeClassifier(str(Path(cv.data.haarcascades) / "haarcascade_eye.xml"))
    best = []
    best_score = None
    for rotation in range(4):
        rotated = cv.equalizeHist(_rotate_image(gray, rotation))
        faces = _detect_haar_faces(classifier, rotated)
        dominant = _merge_overlapping_faces(_dominant_faces(rotated, faces))
        if not dominant:
            continue
        counts = ([_face_eye_count(rotated, face, eyes) for face in dominant]
                  if not eyes.empty() else [0] * len(dominant))
        selected = _prefer_single_eye_verified_face(dominant, counts)
        area = max(item[2] * item[3] for item in selected)
        if len(selected) == 1:
            index = dominant.index(selected[0])
            score = (1, min(counts[index], 2), area, -rotation)
        else:
            score = (0, sum(1 for count in counts if count), area, -rotation)
        if best_score is None or score > best_score:
            best, best_score = selected, score
    return best


@lru_cache(maxsize=1)
def portrait_capability():
    """检查 OpenCV 与人物分类所需的本机人脸检测能力。"""
    try:
        import cv2
        if _model_directory() is not None:
            return "available"
        classifier = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
        return "unavailable" if classifier.empty() else "available"
    except (ImportError, AttributeError, OSError, RuntimeError):
        return "missing_dependency"


def image_for_face(path, page=1):
    from PIL import Image, ImageOps
    import numpy as np
    if path.suffix.lower() == ".pdf":
        import fitz
        with fitz.open(path) as pdf:
            source = pdf[page - 1]
            scale = min(3, 1100 / max(source.rect.width, source.rect.height))
            pixels = source.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            image = Image.frombytes("RGB", (pixels.width, pixels.height), pixels.samples)
    else:
        with Image.open(path) as image_file:
            if image_file.width * image_file.height > 16_000_000:
                raise ValueError("image_limit")
            image = ImageOps.exif_transpose(image_file).convert("RGB")
    image.thumbnail((1100, 1100))
    return np.asarray(image)


def has_person_photo(path, model_dir=None):
    """检测单张近景人脸；优先 YuNet，未部署模型时回退 Haar。"""
    path = Path(path)
    if path.suffix.lower() not in IMAGE_TYPES:
        return False
    try:
        import cv2
        image = image_for_face(path)
        directory = _model_directory(model_dir)
        faces = _yunet_dominant_faces(cv2, image, directory) if directory else _haar_dominant_faces(cv2, image)
        # 多张明显人脸的照片可能是合照，不直接作为法人单人人像自动归档。
        return len(faces) == 1
    except Exception:
        return False


def portrait_assessment(path, filename, rows, *, allow_unlabelled_text=True, model_dir=None):
    """返回人物照片结论、依据和置信度；证件和正文信号始终优先单档归类。"""
    from backend.app.services import demo, intake_rules as rules

    path = Path(path)

    def reject(reason):
        return {"is_portrait": False, "confidence": 0.0, "basis": [], "reason": reason}

    if path.suffix.lower() not in IMAGE_TYPES:
        return reject("not_image")
    if rules.STATE_ID_HINT.search(filename or ""):
        return reject("identity_filename_hint")
    explicit_label = bool(PORTRAIT_LABEL.search(filename or ""))
    if rows and not allow_unlabelled_text and not explicit_label:
        return reject("unlabelled_text")
    # 即使外部命名为照片，证件标题、机读区、编号栏及侧别证据仍优先复核。
    lines = [text for row in rows if (text := rules.body(row.text))]
    text = " ".join(lines)
    if re.search(rf"(?:{demo.DRIVER}|{demo.PASSPORT}|{rules.STATE_ID}|\bP\s*<\s*[A-Z]{{3}}|"
                 r"SOCIAL\s+SECURITY|EMPLOYER\s+IDENTIFICATION)", text):
        return reject("identity_signals")
    if any(rules._AAMVA_SIGNAL.match(rules.body(row.text)) for row in rows):
        return reject("license_signals")
    if rules.license_side(rows, filename, evidence_only=True)[0]:
        return reject("license_side")
    if lines and not explicit_label:
        # 允许背景或水印带少量文字；大段正文、表单词仍交由正文分类链路。
        if len(lines) > 12 or len(text) > 400 or DOCUMENT_TEXT.search(text):
            return reject("text_density")
    if not has_person_photo(path, model_dir):
        return reject("no_dominant_face")
    basis = ["single_dominant_face", "no_identity_signals"]
    if explicit_label:
        basis.insert(0, "explicit_filename")
    elif lines:
        basis.append("short_background_text")
    else:
        basis.append("no_text")
    return {
        "is_portrait": True,
        "confidence": .95 if explicit_label else .86 if lines else .90,
        "basis": basis,
        "reason": "portrait",
    }


def portrait_material(path, filename, rows, *, allow_unlabelled_text=True, model_dir=None):
    """兼容布尔调用；允许随机文件名的人像在无证件/正文信号时自动归类。"""
    return portrait_assessment(
        path, filename, rows, allow_unlabelled_text=allow_unlabelled_text, model_dir=model_dir
    )["is_portrait"]


def approval(root, batch_id):
    """运营登记成对获准摘要，当前批次不会默认做身份比对。"""
    file = root / "photo-match-approved.json"
    try:
        if file.is_symlink() or file.stat().st_size > 128 * 1024:
            return None
        for item in json.loads(file.read_text(encoding="utf-8-sig")):
            if (isinstance(item, dict) and item.get("batch") == batch_id and item.get("approval_ref") and
                    isinstance(item.get("photos"), list) and isinstance(item.get("identities"), list)):
                return item
    except (OSError, ValueError, TypeError):
        pass
    return None


class FaceMatcher:
    """YuNet 定位单脸，SFace 比较。低质、多脸或竞争候选均不自动归组。"""
    def __init__(self, directory):
        import cv2
        detector = directory / "face_detection_yunet_2023mar.onnx"
        recognizer = directory / "face_recognition_sface_2021dec.onnx"
        if not all(path.is_file() and not path.is_symlink() for path in (detector, recognizer)):
            raise FileNotFoundError("face_models_missing")
        self.cv = cv2
        self.detector = cv2.FaceDetectorYN.create(str(detector), "", (320, 320), .90, .3, 500)
        self.recognizer = cv2.FaceRecognizerSF.create(str(recognizer), "")

    def feature(self, path, pages):
        if not 1 <= pages <= 3:
            return None
        features = []
        for page in range(1, pages + 1):
            rgb = image_for_face(path, page)
            image = self.cv.cvtColor(rgb, self.cv.COLOR_RGB2BGR)
            width, height = image.shape[1], image.shape[0]
            self.detector.setInputSize((width, height))
            _, faces = self.detector.detect(image)
            if faces is None:
                continue
            if len(faces) != 1 or min(faces[0][2:4]) < 52:
                return None
            face = faces[0]
            x, y, w, h = map(float, face[:4])
            box = [max(0, x / width), max(0, y / height), min(1, (x + w) / width), min(1, (y + h) / height)]
            features.append((self.recognizer.feature(self.recognizer.alignCrop(image, face)).copy(), page, box))
        return features[0] if len(features) == 1 else None

    def score(self, photograph, identity):
        return self.recognizer.match(photograph, identity, self.cv.FaceRecognizerSF_FR_COSINE)


def unique_match(scores):
    ordered = sorted(scores, key=lambda item: item[0], reverse=True)
    if ordered and ordered[0][0] >= MIN_SCORE and (len(ordered) == 1 or ordered[0][0] - ordered[1][0] >= MIN_MARGIN):
        return ordered[0][1]
    return None


def associate_photos(documents, groups, locate, root, batch_id, factory=FaceMatcher):
    photos = [document for document in documents if document["kind"] == "person_photo"]
    if not photos:
        return
    consent = approval(root, batch_id)
    if not consent:
        for photo in photos:
            photo["review_reason"] = "photo_not_approved"
        return
    # 比对所有获准同批证件，包含尚未归公司的证件，避免漏掉竞争候选。
    identities = [doc for doc in documents if doc["kind"] in ("passport", "license")
                  and doc["sha256"] in consent["identities"]]
    for photo in photos:
        photo["review_reason"] = "photo_not_approved"
    eligible = [photo for photo in photos if photo["sha256"] in consent["photos"]]
    if not eligible:
        return
    if not any(doc.get("association", {}).get("basis") == "located_person_relationship" for doc in identities):
        for photo in eligible:
            photo["review_reason"] = "photo_no_linked_identity"
        return
    try:
        matcher = factory(root.parent.parent / "face-models")
        candidates = [(doc, matcher.feature(locate(doc), doc["pages"])) for doc in identities]
        # 有获准证件未能比较时，无法排除另一个可靠匹配。
        if any(not item for _, item in candidates):
            raise ValueError("incomplete_comparison")
    except Exception:
        for photo in eligible:
            photo["review_reason"] = "photo_match_unavailable"
        return
    for photo in eligible:
        photo["review_reason"] = "photo_no_unique_match"
        try:
            current = matcher.feature(locate(photo), 1)
            matched = unique_match([(matcher.score(current[0], identity[0]), (doc, identity))
                                    for doc, identity in candidates]) if current else None
        except Exception:
            continue
        if not matched:
            continue
        identity, (_, page, box) = matched
        relationship = identity.get("association", {})
        if relationship.get("basis") != "located_person_relationship":
            photo["review_reason"] = "photo_no_linked_identity"
            continue
        group = relationship["group"]
        photo["association"] = {"group": group, "basis": "located_photo_relationship",
                                "proofs": [identity["id"], *relationship["proofs"]],
                                "references": [{"document_id": identity["id"], "page": page, "location": box},
                                               *relationship.get("references", [])]}
        groups[group]["documents"].append(photo["id"])
