from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

import httpx

from pdf_parser.clients._id_card_http import post_json, validate_endpoint
from pdf_parser.config import Settings
from pdf_parser.errors import SystemOneError
from pdf_parser.models import CredentialFieldVerification, CredentialSide, PageLabel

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

_VISIBILITY_QUESTIONS = {
    "visible_front": {
        "type": "choice",
        "instructions": (
            "只看当前图像，判断是否可见中国大陆居民身份证完整或大部分人像面"
            "（人像和姓名、号码等卡面信息）。忽略证件标题、单独头像和普通正文。"
        ),
        "criteria": {"yes": "实际可见身份证人像面", "no": "当前图像看不见该卡面"},
    },
    "visible_back": {
        "type": "choice",
        "instructions": (
            "只看当前图像，判断是否可见中国大陆居民身份证完整或大部分国徽面"
            "（包含独立卡面的国徽、签发机关、有效期限等信息）。忽略正文提及、盖章及省略国徽面的证件。"
        ),
        "criteria": {"yes": "实际可见身份证国徽面", "no": "当前图像看不见该卡面"},
    },
    "credential_subtype": {
        "type": "choice",
        "instructions": "仅就当前图像可见的实体身份证件选择类别。",
        "criteria": {
            "mainland": "大陆居民身份证",
            "offshore": "护照、台胞证或其他境外证件",
            "mixed": "同时可见大陆及境外身份证件",
            "unknown": "没有实体身份证件或类别不清楚",
        },
    },
    "multiple": {
        "type": "choice",
        "instructions": (
            "判断是否可见多份不同的身份证件。同一身份证的正反面算一份。毕业证和营业执照不计。"
        ),
        "criteria": {"yes": "可见多份不同的实体身份凭证", "no": "可确认至多一份或无法判断有多份"},
    },
}

_VERIFICATION_CRITERIA = {
    "match": "目标字段清晰可辨，全部字符与候选值相同",
    "mismatch": "目标字段清晰可定位，至少有一处明确字符不同",
    "unclear": "无法唯一定位目标卡面或无法判断字段是否一致",
}


IdCardChoice = Literal["id_card", "id_card_offshore"]


@dataclass(frozen=True)
class IdCardClassification:
    choice: IdCardChoice
    confidence: float


@dataclass(frozen=True)
class CredentialVisibility:
    front: bool | None
    back: bool | None
    subtype: str
    multiple: bool

    def uncovered(self, sides: set[CredentialSide]) -> bool:
        return (self.front is True and "front" not in sides) or (
            self.back is True and "back" not in sides
        )


class SystemOneClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client
        self.endpoint = settings.systemone_endpoint.strip()
        validate_endpoint(self.endpoint, "PDF_PARSER_SYSTEMONE_ENDPOINT", SystemOneError)

    async def classify(
        self, image: str, *, on_retry: Callable[[], None] | None = None
    ) -> IdCardClassification | None:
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
            on_retry=on_retry,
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

    async def classify_credential_visibility(
        self, image: str, *, page_num: int, on_retry: Callable[[], None]
    ) -> CredentialVisibility:
        service = f"第 {page_num} 页 systemone 证件可见面细查"
        body = await post_json(
            self.client,
            self.endpoint,
            {
                "model": self.settings.systemone_model,
                "request_id": str(uuid4()),
                "state": "这是 PDF 或图像文档的一张完整页面，请独立判断每一种证件是否出现在页中。",
                "images": [image],
                "questions": _VISIBILITY_QUESTIONS,
            },
            service=service,
            error_type=SystemOneError,
            timeout=self.settings.page_ocr_classification_timeout_seconds,
            retries=min(self.settings.retries, 1),
            on_retry=on_retry,
        )
        answers = body.get("answers")
        votes: dict[str, str] = {}
        for key, question in _VISIBILITY_QUESTIONS.items():
            answer = answers.get(key) if isinstance(answers, dict) else None
            choice = answer.get("choice") if isinstance(answer, dict) else None
            confidence = answer.get("confidence") if isinstance(answer, dict) else None
            if (
                not isinstance(choice, str)
                or choice not in question["criteria"]
                or (type(confidence) not in (int, float) or not 0 <= confidence <= 1)
            ):
                raise SystemOneError(f"{service}响应格式无效")
            threshold = (
                max(0.9, self.settings.page_ocr_identity_threshold)
                if key == "multiple"
                else (self.settings.page_ocr_identity_threshold)
            )
            if confidence >= threshold:
                votes[key] = choice
        side_votes = {"yes": True, "no": False}
        return CredentialVisibility(
            front=side_votes.get(votes.get("visible_front", "")),
            back=side_votes.get(votes.get("visible_back", "")),
            subtype=votes.get("credential_subtype", "unknown"),
            multiple=votes.get("multiple") == "yes",
        )

    async def verify_credential_fields(
        self,
        image: str,
        questions: Mapping[str, str],
        *,
        page_num: int,
        on_retry: Callable[[], None],
    ) -> dict[str, CredentialFieldVerification]:
        service = f"第 {page_num} 页 systemone 证件字段复核"
        body = await post_json(
            self.client,
            self.endpoint,
            {
                "model": self.settings.systemone_model,
                "request_id": str(uuid4()),
                "state": "从文档导出的证件卡面子图。请只依据当前图像核对各候选字段。",
                "images": [image],
                "questions": {
                    name: {
                        "type": "choice",
                        "instructions": instructions,
                        "criteria": _VERIFICATION_CRITERIA,
                    }
                    for name, instructions in questions.items()
                },
            },
            service=service,
            error_type=SystemOneError,
            timeout=self.settings.page_ocr_verification_timeout_seconds,
            retries=self.settings.page_ocr_verification_retries,
            on_retry=on_retry,
        )
        answers = body.get("answers")
        results: dict[str, CredentialFieldVerification] = {}
        for name in questions:
            answer = answers.get(name) if isinstance(answers, dict) else None
            choice = answer.get("choice") if isinstance(answer, dict) else None
            confidence = answer.get("confidence") if isinstance(answer, dict) else None
            if (
                choice not in ("match", "mismatch", "unclear")
                or type(confidence) not in (int, float)
                or not 0 <= confidence <= 1
            ):
                raise SystemOneError(f"{service}响应格式无效")
            results[name] = CredentialFieldVerification(
                decision=choice
                if confidence >= self.settings.page_ocr_verification_threshold
                else "unclear",
                confidence=confidence,
            )
        return results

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
