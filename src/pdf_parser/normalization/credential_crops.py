from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from io import BytesIO
from math import isfinite
from typing import Any

from PIL import Image

from pdf_parser.config import Settings
from pdf_parser.errors import PaddleXError

BBox = tuple[int, int, int, int]
_IMAGE_KEY = re.compile(
    r"(?:^|/)img_in_image_box_(-?\d+)_(-?\d+)_(-?\d+)_(-?\d+)\.(?:jpe?g|png)$",
    re.IGNORECASE,
)
_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png"}
_IMAGE_LABELS = {"image", "figure", "chart"}


@dataclass(frozen=True)
class Crop:
    bbox: BBox
    mime_type: str
    content: bytes
    size: tuple[int, int]

    def classifier_jpeg(self, max_side: int) -> bytes:
        if self.mime_type == "image/jpeg" and max(self.size) <= max_side:
            return self.content
        return self._rgb_jpeg(max_side, quality=85)

    def verification_jpeg(self, max_side: int) -> bytes:
        return self._rgb_jpeg(max_side, quality=95)

    def has_single_face_shape(self) -> bool:
        short_side, long_side = sorted(self.size)
        # A square-ish stack or wide strip can contain both faces even when OCR
        # reads just one. Keep those shapes eligible for the regular OCR path.
        return 1.35 <= long_side / short_side <= 2.25

    def _rgb_jpeg(self, max_side: int, *, quality: int) -> bytes:
        try:
            with Image.open(BytesIO(self.content)) as image, BytesIO() as output:
                image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                image.convert("RGB").save(output, "JPEG", quality=quality)
                return output.getvalue()
        except (OSError, ValueError, Image.DecompressionBombError):
            raise PaddleXError("PaddleX 证件候选子图解码失败") from None


def exported_images(raw_page: dict[str, Any]) -> dict[BBox, Any]:
    markdown = raw_page.get("markdown")
    if markdown is None:
        return {}
    if not isinstance(markdown, dict):
        raise PaddleXError("PaddleX Markdown 响应格式无效")
    images = markdown.get("images")
    if images is None:
        return {}
    if not isinstance(images, dict):
        raise PaddleXError("PaddleX Markdown 图片集合格式无效")
    candidates: dict[BBox, Any] = {}
    for key, image in images.items():
        match = _IMAGE_KEY.search(key) if isinstance(key, str) else None
        if match:
            x0, y0, x1, y1 = map(int, match.groups())
            if x0 < x1 and y0 < y1:
                candidates.setdefault((x0, y0, x1, y1), image)
    return candidates


def decode_crop(bbox: BBox, value: Any, settings: Settings) -> Crop | None:
    if not isinstance(value, str):
        raise PaddleXError("PaddleX 证件候选子图格式无效")
    encoded = value.partition(",")[2] if value.startswith("data:") else value
    try:
        content = base64.b64decode(encoded, validate=True)
        with Image.open(BytesIO(content), formats=list(_FORMATS)) as image:
            if (
                max(image.size) < settings.id_card_min_long_side
                or min(image.size) < settings.id_card_min_short_side
            ):
                return None
            return Crop(bbox, _FORMATS[image.format], content, image.size)
    except (OSError, ValueError, Image.DecompressionBombError):
        raise PaddleXError("PaddleX 证件候选子图解码失败") from None


def credential_crops(raw_page: dict[str, Any], settings: Settings) -> list[Crop]:
    images = exported_images(raw_page)
    if not images:
        return []
    pruned = raw_page.get("prunedResult", {})
    if not isinstance(pruned, dict):
        raise PaddleXError("PaddleX 证件布局结果格式无效")
    layout = pruned.get("layout_det_res")
    if layout is not None and not isinstance(layout, dict):
        raise PaddleXError("PaddleX 证件布局检测格式无效")
    blocks = _boxes(pruned.get("parsing_res_list"), "block_label", "block_bbox")
    detections = _boxes((layout or {}).get("boxes"), "label", "coordinate")
    # A surviving image block takes precedence over nested layout-only detections.
    options = [
        box
        for box in images
        if (box in blocks or box in detections or not (blocks or detections)) and _card_shape(box)
    ]
    selected: list[BBox] = []
    for box in sorted(options, key=lambda box: (box not in blocks, -_area(box))):
        if not any(overlaps_existing(box, parent) for parent in selected):
            selected.append(box)
    return [
        crop
        for box in sorted(selected, key=reading_order)
        if (crop := decode_crop(box, images[box], settings)) is not None
    ]


def _boxes(items: Any, label_key: str, bbox_key: str) -> set[BBox]:
    if items is None:
        return set()
    if not isinstance(items, list):
        raise PaddleXError("PaddleX 证件布局框集合格式无效")
    boxes = set()
    for item in items:
        if not isinstance(item, dict):
            raise PaddleXError("PaddleX 证件布局框格式无效")
        label = item.get(label_key)
        if label is not None and not isinstance(label, str):
            raise PaddleXError("PaddleX 证件布局标签格式无效")
        if label not in _IMAGE_LABELS:
            continue
        bbox = item.get(bbox_key)
        if (
            isinstance(bbox, (list, tuple))
            and len(bbox) == 4
            and all(type(coord) in (int, float) and isfinite(coord) for coord in bbox)
        ):
            x0, y0, x1, y1 = bbox
            boxes.add((int(x0), int(y0), int(x1), int(y1)))
    return boxes


def _card_shape(box: BBox) -> bool:
    width, height = box[2] - box[0], box[3] - box[1]
    # Accept rotated cards and close-to-square arrangements of two card faces.
    return max(width, height) <= 4.5 * min(width, height)


def reading_order(box: BBox) -> tuple[int, int]:
    return box[1], box[0]


def same_region(first: BBox, second: BBox) -> bool:
    overlap = _intersection(first, second)
    return overlap >= 0.8 * (_area(first) + _area(second) - overlap)


def overlaps_existing(box: BBox, existing: BBox) -> bool:
    return same_region(box, existing) or (
        _area(existing) >= _area(box) and _intersection(box, existing) >= 0.85 * _area(box)
    )


def _area(box: BBox) -> int:
    return (box[2] - box[0]) * (box[3] - box[1])


def _intersection(first: BBox, second: BBox) -> int:
    width = min(first[2], second[2]) - max(first[0], second[0])
    height = min(first[3], second[3]) - max(first[1], second[1])
    return max(width, 0) * max(height, 0)
