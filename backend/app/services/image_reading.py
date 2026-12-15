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
