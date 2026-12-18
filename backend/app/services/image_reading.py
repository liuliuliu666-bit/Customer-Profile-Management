"""本地识别与预览共用的图片安全解码及方向规范化。原始文件只读。"""
from math import sqrt

from PIL import Image, ImageOps

# iPhone 证件照常见 HEIC/HEIF：装了 pillow-heif 就注册解码器；缺依赖时
# 上传不受影响，解码按「原件无法读取」走人工复核。
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

MAX_DECODE_PIXELS = 32_000_000
MAX_JPEG_SOURCE_PIXELS = 80_000_000
MAX_SIDE = 16_384
# 浏览器/微信/邮件常见变体格式：JFIF 与 JPE 本就是 JPEG 数据（Pillow 统一报
# JPEG）；WebP、BMP、TIFF 由 Pillow 原生解码。TIFF 多页走页数预算，单帧才放行。
STILL_FORMATS = frozenset(("JPEG", "PNG", "HEIF", "WEBP", "BMP", "TIFF"))
MULTI_PAGE_SUFFIXES = frozenset((".gif", ".tiff", ".tif"))


class ProcessingLimit(ValueError):
    """原件超过安全处理预算，保留上传文件供人工处置。"""


class UnreadableOriginal(ValueError):
    """原件损坏、加密或无法按受支持的格式安全读取。"""


def oriented_rgb(path, budget=None, frame=0):
    """EXIF 转正后的整页。缩放保持全幅坐标比例，预览与 OCR 使用同一方向。"""
    suffix = path.suffix.lower()
    try:
        with Image.open(path) as original:
            width, height = original.size
            # A phone portrait can store depth/preview frames as MPO. Use its primary
            # JPEG for evidence, keeping all original frames in the downloaded file.
            mpo_primary = original.format == "MPO" and suffix in (".jpg", ".jpeg", ".jfif", ".jpe") and frame == 0
            multipage = suffix in MULTI_PAGE_SUFFIXES and original.format in ("GIF", "TIFF", "MPO")
            try:
                if multipage and frame:
                    original.seek(frame)
            except (OSError, ValueError):
                raise UnreadableOriginal("unsupported_image") from None
            if max(width, height) > MAX_SIDE:
                raise ProcessingLimit("image_decode_limit")
            if width * height > MAX_DECODE_PIXELS and (original.format == "JPEG" or mpo_primary):
                if width * height > MAX_JPEG_SOURCE_PIXELS:
                    raise ProcessingLimit("image_decode_limit")
                # JPEG draft scales in the decoder before allocating a full bitmap.
                original.draft("RGB", (max(1, width // 2), max(1, height // 2)))
                width, height = original.size
            if width * height > MAX_DECODE_PIXELS:
                raise ProcessingLimit("image_decode_limit")
            if not multipage and not mpo_primary and (
                    original.format not in STILL_FORMATS or
                    getattr(original, "n_frames", 1) != 1 or frame):
                raise UnreadableOriginal("unsupported_image")
            image = ImageOps.exif_transpose(original).convert("RGB")
            if budget and width * height > budget:
                scale = sqrt(budget / (width * height))
                image.thumbnail(tuple(max(1, int(side * scale)) for side in image.size), Image.Resampling.LANCZOS)
            return image
    except Image.DecompressionBombError:
        raise ProcessingLimit("image_decode_limit") from None
    except (OSError, SyntaxError, OverflowError, EOFError):
        raise UnreadableOriginal("damaged_image") from None

OCR_UPSCALE_LONG_SIDE = 1800
OCR_UPSCALE_MIN_LONG_SIDE = 1200
OCR_UPSCALE_MAX_SCALE = 3.0


def prepare_ocr_image(array, max_pixels=None):
    """仅做保持页面几何的 OCR 增强：小图放大、低对比度 CLAHE、轻度锐化。

    输入为 RGB/灰度 numpy 数组。输出不旋转、不裁剪，因此归一化定位坐标与原件预览
    仍然一致；空白或极低对比度图不做处理，避免放大噪点。
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return array
    if not isinstance(array, np.ndarray) or array.ndim not in (2, 3) or not array.size:
        return array
    height, width = array.shape[:2]
    if height < 2 or width < 2:
        return array
    source = array if array.dtype == np.uint8 else np.clip(array, 0, 255).astype(np.uint8)
    gray = cv2.cvtColor(source, cv2.COLOR_RGB2GRAY) if source.ndim == 3 else source
    step_y, step_x = max(1, height // 256), max(1, width // 256)
    sample = gray[::step_y, ::step_x]
    p2, p98 = np.percentile(sample, (2, 98))
    if p98 - p2 < 10:
        return source

    image = source
    changed = False
    longest = max(height, width)
    if longest < OCR_UPSCALE_MIN_LONG_SIDE:
        scale = min(OCR_UPSCALE_MAX_SCALE, OCR_UPSCALE_LONG_SIDE / longest)
        if max_pixels:
            scale = min(scale, (float(max_pixels) / (height * width)) ** 0.5)
        if scale > 1.05:
            image = cv2.resize(
                image,
                (max(1, round(width * scale)), max(1, round(height * scale))),
                interpolation=cv2.INTER_CUBIC,
            )
            changed = True
            gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY) if image.ndim == 3 else image
            sample = gray[::max(1, image.shape[0] // 256), ::max(1, image.shape[1] // 256)]

    if p98 - p2 < 90 or float(sample.std()) < 35:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        if image.ndim == 3:
            lab = cv2.cvtColor(image, cv2.COLOR_RGB2LAB)
            lightness, a_channel, b_channel = cv2.split(lab)
            lightness = cv2.normalize(clahe.apply(lightness), None, 0, 255, cv2.NORM_MINMAX)
            image = cv2.cvtColor(
                cv2.merge((lightness, a_channel, b_channel)), cv2.COLOR_LAB2RGB
            )
        else:
            image = cv2.normalize(clahe.apply(image), None, 0, 255, cv2.NORM_MINMAX)
        changed = True
        gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY) if image.ndim == 3 else image

    if cv2.Laplacian(gray, cv2.CV_64F).var() < 60:
        blurred = cv2.GaussianBlur(image, (0, 0), 1.0)
        image = cv2.addWeighted(image, 1.25, blurred, -0.25, 0)
        changed = True
    return image if changed else source
