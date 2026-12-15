"""本机人物照片分类和同批证件照比对。仅保存结论和位置，特征留在内存。"""
import json
import re
from functools import lru_cache
from pathlib import Path

IMAGE_TYPES = {".jpg", ".jpeg", ".jfif", ".jpe", ".png", ".webp", ".bmp", ".tif", ".tiff"}
MIN_SCORE = 0.60
MIN_MARGIN = 0.12


@lru_cache(maxsize=1)
def portrait_capability():
    """检查 OpenCV 与人物分类所需的本机检测级联。"""
    try:
        import cv2
        classifier = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
        return "unavailable" if classifier.empty() else "available"
    except (ImportError, AttributeError, OSError, RuntimeError):
        return "missing_dependency"


def image_for_face(path, page=1):
    from PIL import Image, ImageOps
    import numpy as np
    if path.suffix == ".pdf":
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


def has_person_photo(path):
    """人脸存在检测与身份比对是两项操作；这里只把照片从无正文中分开。"""
    if path.suffix not in IMAGE_TYPES:
        return False
    try:
        import cv2
        import numpy as np
        image = cv2.cvtColor(image_for_face(path), cv2.COLOR_RGB2GRAY)
        detector = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
        # 缩小后的街景也可能含小人脸。只将占画面明显比例的近景人脸归为人物照片。
        for rotation in range(4):
            rotated = cv2.equalizeHist(np.ascontiguousarray(np.rot90(image, rotation)))
            faces = detector.detectMultiScale(rotated, scaleFactor=1.06, minNeighbors=5, minSize=(32, 32))
            if any(width * height >= image.size * .04 for _, _, width, height in faces):
                return True
        return False
    except Exception:
        return False


def portrait_material(path, filename, rows, *, allow_unlabelled_text=False):
    """其余图像以本机人像检测佐证照片。带字的入档照片另须明确文件名。"""
    from backend.app.services import demo, intake_rules as rules

    if path.suffix.lower() not in IMAGE_TYPES or rules.STATE_ID_HINT.search(filename):
        return False
    if (rows and not allow_unlabelled_text
            and not re.search(r"法人照片|人像|证件照|照片|photo_|selfie", filename or "", re.I)):
        return False
    # 即使外部命名为照片，证件标题、机读区、编号栏及侧别证据仍优先复核。
    text = " ".join(rules.body(row.text) for row in rows)
    if re.search(rf"(?:{demo.DRIVER}|{demo.PASSPORT}|{rules.STATE_ID}|\bP\s*<\s*[A-Z]{{3}})", text):
        return False
    if any(rules._AAMVA_SIGNAL.match(rules.body(row.text)) for row in rows):
        return False
    return not rules.license_side(rows, filename, evidence_only=True)[0] and has_person_photo(path)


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
