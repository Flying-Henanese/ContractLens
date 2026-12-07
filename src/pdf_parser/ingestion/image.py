from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Literal

from PIL import Image, ImageOps

from pdf_parser.errors import InvalidImageError

ImageFormat = Literal["bmp", "jpeg", "png", "tiff", "webp"]
_MAX_SOURCE_PIXELS = 40_000_000


def detect_image_format(content: bytes) -> ImageFormat | None:
    """Return the supported image format identified from its binary signature."""
    if content.startswith(b"BM"):
        return "bmp"
    if content.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if content.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if len(content) >= 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "webp"
    return None


def read_page_image(path: Path, *, max_image_side: int) -> bytes:
    try:
        content = path.read_bytes()
    except OSError:
        raise InvalidImageError("无法读取页级 OCR 图像") from None
    return prepare_page_image(content, max_image_side=max_image_side)


def prepare_page_image(content: bytes, *, max_image_side: int) -> bytes:
    """Encode the first image frame as an upright, bounded RGB JPEG."""
    try:
        with Image.open(BytesIO(content)) as source:
            if source.width * source.height > _MAX_SOURCE_PIXELS:
                raise InvalidImageError("图像像素数超过页级 OCR 上限")
            image = ImageOps.exif_transpose(source)
            if image.mode.startswith("I;16"):
                image = image.convert("I").point(lambda value: value / 257).convert("L")
            image.thumbnail((max_image_side, max_image_side), Image.Resampling.LANCZOS)
            return encode_page_jpeg(image)
    except (OSError, ValueError, Image.DecompressionBombError):
        raise InvalidImageError("无法读取页级 OCR 图像") from None


def encode_page_jpeg(image: Image.Image) -> bytes:
    if "A" in image.getbands() or "transparency" in image.info:
        layer = image.convert("RGBA")
        rgb = Image.new("RGB", image.size, "white")
        rgb.paste(layer, mask=layer.getchannel("A"))
    else:
        rgb = image.convert("RGB")
    with rgb, BytesIO() as stream:
        rgb.save(stream, format="JPEG", quality=90)
        return stream.getvalue()
