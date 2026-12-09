from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, TypedDict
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


class _ChoiceQuestion(TypedDict):
    type: Literal["choice"]
    instructions: str
    criteria: dict[str, str]


_CARD_FACE_QUESTION: _ChoiceQuestion = {
    "type": "choice",
    "instructions": (
        "只看这张裁图，判断中国大陆实体居民身份证卡面的数目和面别，忽略本请求里的候选日期。"
        "先看整张图，若存在两张或更多可辨识的卡面，即使同属一张身份证、同面重复、并排、上下排，"
        "或只有一张卡面的日期清楚，均选 both。只有恰好一个可辨认卡面时才选 front 或 back。"
        "忽略单独人像、印章、徽章、证书、普通正文提及和无法判定面别的局部碎片。"
    ),
    "criteria": {
        "front": "仅有一个人像面，带人像和身份信息，无其他身份证卡面",
        "back": "仅有一个国徽面，带国徽、证件标题、签发机关或有效期限，无其他身份证卡面",
        "both": "可见两个或更多身份证卡面，包括正反并排或同一面重复",
        "other": "无可确认的大陆实体居民身份证卡面",
    },
}

_LOCATED_PERIOD_CRITERIA = {
    "match": "唯一国徽面，目标字段清晰可辨，全部字符与候选值相同",
    "mismatch": "唯一国徽面，目标字段清晰可辨，至少一处明确字符不同",
    "unclear": "图中有多面、没有唯一国徽面，或有效期限无法辨认",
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


@dataclass(frozen=True)
class CredentialCropVerification:
    card_face: str | None
    valid_period: CredentialFieldVerification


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
        answers = await self._verify_choices(
            image,
            {
                name: {"type": "choice", "instructions": text, "criteria": _VERIFICATION_CRITERIA}
                for name, text in questions.items()
            },
            state="从文档导出的证件卡面子图。请只依据当前图像核对各候选字段。",
            page_num=page_num,
            on_retry=on_retry,
        )
        return {name: self._field_vote(*answer) for name, answer in answers.items()}

    async def verify_credential_crop(
        self, image: str, period: str, *, page_num: int, on_retry: Callable[[], None]
    ) -> CredentialCropVerification:
        answers = await self._verify_choices(
            image,
            {
                "card_face": _CARD_FACE_QUESTION,
                "valid_period_match": {
                    "type": "choice",
                    "instructions": (
                        f"只核对图中恰好一个可辨认的实体大陆居民身份证国徽面的有效期限与候选值「{period}」。"
                        "先看全图，如果有两张或更多身份证卡面，或是仅有人像面、证书、无证件、"
                        "或无法唯一定位国徽面，必须选 unclear，即便某处日期与候选值一致。"
                        "仅在确认唯一单独国徽面时逐字符比较起止日期或长期，忽略日期分隔符和空格。"
                        "只看图中可见字符，不按证件规则推断，不比较其他日期。"
                    ),
                    "criteria": _LOCATED_PERIOD_CRITERIA,
                },
            },
            state="这是常规布局导出的单张子图，只依据当前图片分别回答两个问题。",
            page_num=page_num,
            on_retry=on_retry,
        )
        face, confidence = answers["card_face"]
        # A possible composite blocks attribution even below the field threshold.
        if face != "both" and confidence < self.settings.page_ocr_verification_threshold:
            face = None
        return CredentialCropVerification(face, self._field_vote(*answers["valid_period_match"]))

    def _field_vote(self, choice: str, confidence: float) -> CredentialFieldVerification:
        decision = (
            choice if confidence >= self.settings.page_ocr_verification_threshold else "unclear"
        )
        return CredentialFieldVerification.model_validate(
            {"decision": decision, "confidence": confidence}
        )

    async def _verify_choices(
        self,
        image: str,
        questions: Mapping[str, _ChoiceQuestion],
        *,
        state: str,
        page_num: int,
        on_retry: Callable[[], None],
    ) -> dict[str, tuple[str, float]]:
        service = f"第 {page_num} 页 systemone 证件字段复核"
        body = await post_json(
            self.client,
            self.endpoint,
            {
                "model": self.settings.systemone_model,
                "request_id": str(uuid4()),
                "state": state,
                "images": [image],
                "questions": dict(questions),
            },
            service=service,
            error_type=SystemOneError,
            timeout=self.settings.page_ocr_verification_timeout_seconds,
            retries=self.settings.page_ocr_verification_retries,
            on_retry=on_retry,
        )
        answers = body.get("answers")
        results = {}
        for name, question in questions.items():
            answer = answers.get(name) if isinstance(answers, dict) else None
            choice = answer.get("choice") if isinstance(answer, dict) else None
            confidence = answer.get("confidence") if isinstance(answer, dict) else None
            if (
                not isinstance(choice, str)
                or choice not in question["criteria"]
                or type(confidence) not in (int, float)
                or not 0 <= confidence <= 1
            ):
                raise SystemOneError(f"{service}响应格式无效")
            results[name] = (choice, float(confidence))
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
