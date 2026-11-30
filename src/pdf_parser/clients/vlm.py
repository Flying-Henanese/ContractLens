from __future__ import annotations

import httpx

from pdf_parser.clients._id_card_http import post_json, validate_endpoint
from pdf_parser.config import Settings
from pdf_parser.errors import VlmOcrError


class VlmOcrClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client
        endpoint = settings.vlm_endpoint.strip().rstrip("/")
        validate_endpoint(endpoint, "PDF_PARSER_VLM_ENDPOINT", VlmOcrError)
        self.endpoint = f"{endpoint}/v1/chat/completions"

    async def recognize(self, image: str) -> str:
        payload = {
            "model": self.settings.vlm_model,
            "temperature": 0,
            "max_completion_tokens": self.settings.id_card_max_tokens,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": image}},
                        {"type": "text", "text": "OCR:"},
                    ],
                }
            ],
        }
        body = await post_json(
            self.client,
            self.endpoint,
            payload,
            service="证件二次 OCR",
            error_type=VlmOcrError,
            timeout=self.settings.id_card_ocr_timeout_seconds,
            retries=self.settings.retries,
        )
        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        message = choice.get("message") if isinstance(choice, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise VlmOcrError("证件二次 OCR 响应缺少文本内容")
        if choice.get("finish_reason") == "length":
            raise VlmOcrError("证件二次 OCR 达到文本长度上限")
        return content
