from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

import httpx

from pdf_parser.clients._id_card_http import post_json, validate_endpoint
from pdf_parser.config import Settings
from pdf_parser.errors import SystemOneError
from pdf_parser.models import PageLabel

_LOGGER = logging.getLogger(__name__)
_CRITERIA = {
    "id_card": "中国大陆居民身份证的人像面或国徽面",
    "id_card_offshore": "护照、台胞证、港澳通行证及港澳台或境外身份证件",
    "other": "其他图像，包括印章、徽章、图标、照片和非身份证件",
}
_PAGE_QUESTIONS: dict[PageLabel, dict[str, str | dict[str, str]]] = {
    "id_card": {
        "type": "choice",
        "instructions": (
            "判断整页中是否可见实体居民身份证、境外身份证件、护照的人像面或背面图像。"
            "电子身份证件只在 electronic_credential 判断。"
            "忽略正文、清单或附件标题中的证件名称及号码。"
        ),
        "criteria": {"yes": "看得到独立身份证件图像", "no": "看不到实体身份证件图像"},
    },
    "electronic_credential": {
        "type": "choice",
        "instructions": (
            "判断整页中是否可见电子身份证或电子身份凭证的实际图像，例如电子证照页面上有本人信息、"
            "人像、身份号码或国徽。忽略正文提及、普通居民身份证扫描件、营业执照和普通证书。"
        ),
        "criteria": {"yes": "看得到电子身份凭证本身", "no": "看不到电子身份凭证本身"},
    },
    "certificate": {
        "type": "choice",
        "instructions": (
            "判断整页中是否可见实际毕业证书、资格或资质证书、营业执照等证书或执照，其图像上应可见"
            "标题与至少一个证书内容字段（姓名、主体、编号、签发机构、日期等）。"
            "忽略仅在正文、附件标题、目录和表格中提及证书的页面。"
        ),
        "criteria": {"yes": "看得到证书或执照本身", "no": "看不到证书或执照本身"},
    },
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
            retries=min(self.settings.retries, 1),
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

    async def classify_page(
        self, image: str, *, page_num: int, on_retry: Callable[[], None]
    ) -> list[PageLabel]:
        service = f"第 {page_num} 页 systemone 分类"
        body = await post_json(
            self.client,
            self.endpoint,
            {
                "model": self.settings.systemone_model,
                "request_id": str(uuid4()),
                "state": "这是 PDF 或图像文档的一张完整页面，请独立判断每一种证件是否出现在页中。",
                "images": [image],
                "questions": _PAGE_QUESTIONS,
            },
            service=service,
            error_type=SystemOneError,
            timeout=self.settings.page_ocr_classification_timeout_seconds,
            retries=min(self.settings.retries, 1),
            on_retry=on_retry,
        )
        answers = body.get("answers")
        scores: dict[PageLabel, float] = {}
        for label in _PAGE_QUESTIONS:
            answer = answers.get(label) if isinstance(answers, dict) else None
            choice = answer.get("choice") if isinstance(answer, dict) else None
            confidence = answer.get("confidence") if isinstance(answer, dict) else None
            if (
                choice not in ("yes", "no")
                or type(confidence) not in (int, float)
                or not 0 <= confidence <= 1
            ):
                raise SystemOneError(f"{service}响应格式无效")
            if choice == "yes":
                scores[label] = float(confidence)

        labels: list[PageLabel] = []
        electronic_threshold = self.settings.page_ocr_electronic_threshold
        if scores.get("id_card", -1) >= self.settings.page_ocr_identity_threshold:
            labels.append("id_card")
            # A weak electronic vote often describes the same physical card.
            electronic_threshold = max(
                electronic_threshold, self.settings.page_ocr_identity_threshold
            )
        if scores.get("electronic_credential", -1) >= electronic_threshold:
            labels.append("electronic_credential")
        if scores.get("certificate", -1) >= self.settings.page_ocr_certificate_threshold:
            labels.append("certificate")
        return labels
