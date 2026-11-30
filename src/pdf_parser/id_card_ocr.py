from __future__ import annotations

import asyncio
import base64
import re
from io import BytesIO
from typing import Any

import httpx
from PIL import Image

from pdf_parser._async import gather_cancel_on_failure
from pdf_parser.clients.systemone import SystemOneClient
from pdf_parser.clients.vlm import VlmOcrClient
from pdf_parser.config import Settings
from pdf_parser.errors import PaddleXError
from pdf_parser.normalization.id_card import RecognizedIdCard

_IMAGE_KEY = re.compile(
    r"(?:^|/)img_in_image_box_(-?\d+)_(-?\d+)_(-?\d+)_(-?\d+)\.(?:jpe?g|png)$",
    re.IGNORECASE,
)
_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png"}


class IdCardEnhancer:
    """Classify and recognize candidate images using one document-scoped connection pool."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.classifier = SystemOneClient(settings, client)
        self.ocr = VlmOcrClient(settings, client)
        self.classification_slots = asyncio.Semaphore(settings.systemone_concurrency)
        self.ocr_slots = asyncio.Semaphore(settings.id_card_ocr_concurrency)

    async def recognize_page(self, raw_page: dict[str, Any]) -> list[RecognizedIdCard]:
        markdown = raw_page.get("markdown")
        if markdown is None:
            return []
        if not isinstance(markdown, dict):
            raise PaddleXError("PaddleX Markdown 响应格式无效")
        images = markdown.get("images")
        if images is None:
            return []
        if not isinstance(images, dict):
            raise PaddleXError("PaddleX Markdown 图片集合格式无效")
        candidates = {}
        for key, image in images.items():
            match = _IMAGE_KEY.search(key) if isinstance(key, str) else None
            if match is None:
                continue
            x0, y0, x1, y1 = map(int, match.groups())
            if x0 < x1 and y0 < y1:
                candidates.setdefault((x0, y0, x1, y1), image)
        recognized = await gather_cancel_on_failure(
            *(self._recognize_crop(bbox, image) for bbox, image in candidates.items())
        )
        return [card for card in recognized if card is not None]

    async def _recognize_crop(
        self, bbox: tuple[int, int, int, int], image: Any
    ) -> RecognizedIdCard | None:
        async with self.classification_slots:
            prepared = await asyncio.to_thread(_prepare_image, image, self.settings)
            if prepared is None:
                return None
            mime_type, original, thumbnail = prepared
            choice = await self.classifier.classify(_data_url("image/jpeg", thumbnail))
        if choice is None:
            return None
        async with self.ocr_slots:
            text = await self.ocr.recognize(_data_url(mime_type, original))
        return RecognizedIdCard(bbox, choice.choice, choice.confidence, text)


def _prepare_image(value: Any, settings: Settings) -> tuple[str, bytes, bytes] | None:
    if not isinstance(value, str):
        raise PaddleXError("PaddleX 证件候选子图格式无效")
    encoded = value.partition(",")[2] if value.startswith("data:") else value
    try:
        original = base64.b64decode(encoded, validate=True)
        with Image.open(BytesIO(original), formats=list(_FORMATS)) as image:
            mime_type = _FORMATS[image.format]
            if (
                max(image.size) < settings.id_card_min_long_side
                or min(image.size) < settings.id_card_min_short_side
            ):
                return None
            side = settings.systemone_max_image_side
            if mime_type == "image/jpeg" and max(image.size) <= side:
                return mime_type, original, original
            image.thumbnail((side, side), Image.Resampling.LANCZOS)
            with BytesIO() as stream:
                image.convert("RGB").save(stream, "JPEG", quality=85)
                return mime_type, original, stream.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise PaddleXError("PaddleX 证件候选子图解码失败") from None


def _data_url(mime_type: str, image: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(image).decode('ascii')}"
