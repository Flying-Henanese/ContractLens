from __future__ import annotations

from collections.abc import Callable

import httpx

from pdf_parser.clients._id_card_http import post_json, validate_endpoint
from pdf_parser.config import Settings
from pdf_parser.errors import VlmOcrError, VlmOcrRepetitiveTruncationError


class VlmOcrClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client
        endpoint = settings.vlm_endpoint.strip().rstrip("/")
        validate_endpoint(endpoint, "PDF_PARSER_VLM_ENDPOINT", VlmOcrError)
        self.endpoint = f"{endpoint}/v1/chat/completions"

    async def recognize(self, image: str) -> str:
        return await self._recognize(
            image,
            service="证件二次 OCR",
            max_tokens=self.settings.id_card_max_tokens,
            timeout=self.settings.id_card_ocr_timeout_seconds,
            retries=min(self.settings.retries, 1),
        )

    async def recognize_page(
        self,
        image: str,
        *,
        page_num: int,
        on_retry: Callable[[], None],
        recovery_timeout: float | None = None,
    ) -> str:
        return await self._recognize(
            image,
            service=f"第 {page_num} 页整页 OCR",
            max_tokens=self.settings.page_ocr_max_tokens,
            timeout=(
                self.settings.page_ocr_timeout_seconds
                if recovery_timeout is None
                else recovery_timeout
            ),
            retries=self.settings.page_ocr_retries if recovery_timeout is None else 0,
            on_retry=on_retry,
            strict_completion=True,
            allow_recovery=recovery_timeout is None,
            validate_recovery=recovery_timeout is not None,
        )

    async def recognize_credential_crop(
        self, image: str, *, page_num: int, on_retry: Callable[[], None]
    ) -> str:
        return await self._recognize(
            image,
            service=f"第 {page_num} 页证件子图补读",
            max_tokens=self.settings.page_ocr_fallback_crop_max_tokens,
            timeout=self.settings.page_ocr_fallback_crop_timeout_seconds,
            retries=self.settings.page_ocr_retries,
            on_retry=on_retry,
            strict_completion=True,
        )

    async def _recognize(
        self,
        image: str,
        *,
        service: str,
        max_tokens: int,
        timeout: float,
        retries: int,
        on_retry: Callable[[], None] | None = None,
        strict_completion: bool = False,
        allow_recovery: bool = False,
        validate_recovery: bool = False,
    ) -> str:
        payload = {
            "model": self.settings.vlm_model,
            "temperature": 0,
            "max_completion_tokens": max_tokens,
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
            service=service,
            error_type=VlmOcrError,
            timeout=timeout,
            retries=retries,
            on_retry=on_retry,
        )
        choices = body.get("choices")
        if strict_completion and (not isinstance(choices, list) or len(choices) != 1):
            raise VlmOcrError(f"{service} 响应应包含一项 OCR 结果")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict):
            raise VlmOcrError(f"{service} 响应缺少文本内容")
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise VlmOcrError(f"{service} 响应缺少文本内容")
        finish_reason = choice.get("finish_reason")
        if finish_reason == "length":
            if allow_recovery and _has_repeated_tail(content):
                raise VlmOcrRepetitiveTruncationError(f"{service} 达到文本长度上限")
            raise VlmOcrError(f"{service} 达到文本长度上限")
        if strict_completion and finish_reason != "stop":
            raise VlmOcrError(f"{service} 未正常结束")
        if validate_recovery and (not content.strip() or _has_repeated_tail(content)):
            raise VlmOcrError(f"{service} 缩图恢复未返回可用文本")
        return content


def _has_repeated_tail(content: str) -> bool:
    # Require an exact short period across most of a substantial tail. Truncation can
    # cut the final repeat midway, so compare shifted strings instead of counting lines.
    tail = "".join(content.split())[-4096:]
    if len(tail) < 256:
        return False
    suffix = tail[len(tail) // 4 :]
    max_period = min(128, len(suffix) // 4)
    return any(suffix[period:] == suffix[:-period] for period in range(1, max_period + 1))
