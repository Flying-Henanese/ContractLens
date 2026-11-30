from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

import httpx

from pdf_parser.clients._id_card_http import post_json, validate_endpoint
from pdf_parser.config import Settings
from pdf_parser.errors import SystemOneError

_LOGGER = logging.getLogger(__name__)
_CRITERIA = {
    "id_card": "中国大陆居民身份证的人像面或国徽面",
    "id_card_offshore": "护照、台胞证、港澳通行证及港澳台或境外身份证件",
    "other": "其他图像，包括印章、徽章、图标、照片和非身份证件",
}

IdCardChoice = Literal["id_card", "id_card_offshore"]


@dataclass(frozen=True)
class IdCardClassification:
    choice: IdCardChoice
    confidence: float


class SystemOneClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client
        self.endpoint = settings.systemone_endpoint.strip()
        validate_endpoint(self.endpoint, "PDF_PARSER_SYSTEMONE_ENDPOINT", SystemOneError)

    async def classify(self, image: str) -> IdCardClassification | None:
        request_id = str(uuid4())
        started_at = time.perf_counter()
        payload = {
            "model": self.settings.systemone_model,
            "request_id": request_id,
            "state": "一张从文档页面裁切的图片",
            "images": [image],
            "questions": {
                "doc_type": {
                    "type": "choice",
                    "instructions": "根据该图片本身选择最符合的证件类别。",
                    "criteria": _CRITERIA,
                }
            },
        }
        body = await post_json(
            self.client,
            self.endpoint,
            payload,
            service="systemone",
            error_type=SystemOneError,
            timeout=self.settings.systemone_timeout_seconds,
            retries=self.settings.retries,
        )
        answers = body.get("answers")
        answer = answers.get("doc_type") if isinstance(answers, dict) else None
        if not isinstance(answer, dict):
            raise SystemOneError("systemone 响应缺少 answers.doc_type")
        choice = answer.get("choice")
        confidence = answer.get("confidence")
        if (
            choice not in ("id_card", "id_card_offshore", "other")
            or type(confidence) not in (int, float)
            or not 0 <= confidence <= 1
        ):
            raise SystemOneError("systemone 分类结果不符合协议")
        threshold = self.settings.systemone_threshold
        _LOGGER.info(
            "systemone request_id=%s model=%s choice=%s confidence=%.4f "
            "threshold=%.4f elapsed_ms=%.1f",
            request_id,
            self.settings.systemone_model,
            choice,
            confidence,
            threshold,
            (time.perf_counter() - started_at) * 1000,
        )
        if choice in ("id_card", "id_card_offshore") and confidence >= threshold:
            return IdCardClassification(choice, float(confidence))
        return None
