from __future__ import annotations

import asyncio
import base64
from typing import Any

import httpx

from pdf_parser._async import gather_cancel_on_failure
from pdf_parser.clients.systemone import SystemOneClient
from pdf_parser.clients.vlm import VlmOcrClient
from pdf_parser.config import Settings
from pdf_parser.normalization.credential_crops import BBox, decode_crop, exported_images
from pdf_parser.normalization.id_card import RecognizedIdCard


class IdCardEnhancer:
    """Classify and recognize candidate images using one document-scoped connection pool."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.classifier = SystemOneClient(settings, client)
        self.ocr = VlmOcrClient(settings, client)
        self.classification_slots = asyncio.Semaphore(settings.systemone_concurrency)
        self.ocr_slots = asyncio.Semaphore(settings.id_card_ocr_concurrency)

    async def recognize_page(self, raw_page: dict[str, Any]) -> list[RecognizedIdCard]:
        candidates = exported_images(raw_page)
        recognized = await gather_cancel_on_failure(
            *(self._recognize_crop(bbox, image) for bbox, image in candidates.items())
        )
        return [card for card in recognized if card is not None]

    async def _recognize_crop(self, bbox: BBox, image: Any) -> RecognizedIdCard | None:
        async with self.classification_slots:
            crop = await asyncio.to_thread(decode_crop, bbox, image, self.settings)
            if crop is None:
                return None
            thumbnail = await asyncio.to_thread(
                crop.classifier_jpeg, self.settings.systemone_max_image_side
            )
            choice = await self.classifier.classify(image_data_url("image/jpeg", thumbnail))
        if choice is None:
            return None
        async with self.ocr_slots:
            text = await self.ocr.recognize(image_data_url(crop.mime_type, crop.content))
        return RecognizedIdCard(bbox, choice.choice, choice.confidence, text)


def image_data_url(mime_type: str, image: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(image).decode('ascii')}"
