from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from pdf_parser._async import finish_in_thread
from pdf_parser.clients.paddlex import PaddleXClient
from pdf_parser.clients.systemone import CredentialVisibility, SystemOneClient
from pdf_parser.clients.vlm import VlmOcrClient
from pdf_parser.config import Settings
from pdf_parser.errors import PaddleXError
from pdf_parser.id_card_ocr import image_data_url
from pdf_parser.ingestion.image import read_page_image
from pdf_parser.ingestion.pdf import read_pdf_page, render_pdf_page
from pdf_parser.models import (
    CredentialFieldVerification,
    CredentialSide,
    CredentialType,
    PageCredential,
    PageLabel,
    PageResult,
)
from pdf_parser.normalization.credential_crops import (
    BBox,
    Crop,
    credential_crops,
    overlaps_existing,
    reading_order,
)
from pdf_parser.normalization.credentials import (
    CredentialDetector,
    CredentialRead,
    MainlandCredentialDetector,
    merge_reads,
    merge_valid_period_recheck,
    unknown_credential,
)
from pdf_parser.normalization.id_card import RecognizedIdCard

_LOGGER = logging.getLogger("uvicorn.error.pdf_parser.page_ocr")


@dataclass(frozen=True)
class _PageCrops:
    crops: list[Crop]
    legacy_cards: list[RecognizedIdCard] | None


class CredentialCandidates:
    """Join the layout and classification branches without retaining raw layout responses."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._excluded: set[int] = set()
        self._pages: dict[int, _PageCrops | PaddleXError] = {}

    def record_labels(self, page_num: int, labels: list[PageLabel]) -> None:
        if "id_card" not in labels:
            self._excluded.add(page_num)
            self._pages.pop(page_num, None)

    async def capture(
        self, page_num: int, raw_page: dict[str, Any], legacy_cards: list[RecognizedIdCard] | None
    ) -> None:
        if page_num in self._excluded:
            return
        try:
            crops = await asyncio.to_thread(credential_crops, raw_page, self.settings)
        except PaddleXError as exc:
            if page_num not in self._excluded:
                self._pages[page_num] = PaddleXError(exc.safe_message)
        else:
            if page_num not in self._excluded:
                self._pages[page_num] = _PageCrops(crops, legacy_cards)

    def take(self, page_num: int) -> _PageCrops:
        result = self._pages.pop(page_num, _PageCrops([], None))
        if isinstance(result, PaddleXError):
            raise result
        return result


@dataclass
class _FallbackMetrics:
    fallback_pages: int = 0
    credential_visibility_calls: int = 0
    low_threshold_layout_calls: int = 0
    fallback_crop_classified: int = 0
    fallback_crop_ocr_calls: int = 0
    fallback_retries: int = 0
    review_flagged_pages: int = 0
    low_threshold_layout_ms: float = 0.0
    fallback_crop_classification_ms: float = 0.0
    fallback_crop_ocr_ms: float = 0.0
    verification_pages: int = 0
    verification_calls: int = 0
    verification_match: int = 0
    verification_mismatch: int = 0
    verification_unclear: int = 0
    verification_unlocated: int = 0
    verification_ambiguous: int = 0
    verification_crop_limit: int = 0
    verification_location_calls: int = 0
    verification_target_ocr_calls: int = 0
    verification_legacy_reused: int = 0
    verification_ms: float = 0.0
    verification_retries: int = 0

    def retry(self) -> None:
        self.fallback_retries += 1

    def retry_verification(self) -> None:
        self.verification_retries += 1


class CredentialFallback:
    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient,
        request_id: str,
        detector: CredentialDetector | None = None,
    ) -> None:
        self.settings = settings
        self.paddlex = PaddleXClient(settings, client)
        self.classifier = SystemOneClient(settings, client)
        self.ocr = VlmOcrClient(settings, client)
        self.detector = detector or MainlandCredentialDetector()
        self.request_id = request_id
        self.metrics = _FallbackMetrics()

    async def supplement(
        self,
        pages: list[PageResult],
        candidates: CredentialCandidates,
        path: Path,
        *,
        is_image: bool,
    ) -> None:
        started = time.perf_counter()
        try:
            for page in pages:
                if "id_card" not in (page.page_labels or []):
                    page.page_credentials = []
                    continue
                page.page_credentials = await self._supplement_page(
                    page, candidates.take(page.page_num), path, is_image=is_image
                )
                if any(result.needs_review for result in page.page_credentials):
                    self.metrics.review_flagged_pages += 1
        finally:
            metrics = self.metrics
            _LOGGER.info(
                "credential_fallback request_id=%s fallback_elapsed_ms=%.1f fallback_pages=%d "
                "credential_visibility_calls=%d low_threshold_layout_calls=%d "
                "fallback_crop_classified=%d "
                "fallback_crop_ocr_calls=%d "
                "fallback_retries=%d review_flagged_pages=%d low_threshold_layout_ms=%.1f "
                "fallback_crop_classification_ms=%.1f fallback_crop_ocr_ms=%.1f "
                "verification_calls=%d verification_match=%d verification_mismatch=%d "
                "verification_unclear=%d verification_ms=%.1f verification_retries=%d "
                "verification_pages=%d verification_location_calls=%d verification_unlocated=%d "
                "verification_ambiguous=%d verification_crop_limit=%d "
                "verification_target_ocr_calls=%d verification_legacy_reused=%d",
                self.request_id,
                (time.perf_counter() - started) * 1000,
                metrics.fallback_pages,
                metrics.credential_visibility_calls,
                metrics.low_threshold_layout_calls,
                metrics.fallback_crop_classified,
                metrics.fallback_crop_ocr_calls,
                metrics.fallback_retries,
                metrics.review_flagged_pages,
                metrics.low_threshold_layout_ms,
                metrics.fallback_crop_classification_ms,
                metrics.fallback_crop_ocr_ms,
                metrics.verification_calls,
                metrics.verification_match,
                metrics.verification_mismatch,
                metrics.verification_unclear,
                metrics.verification_ms,
                metrics.verification_retries,
                metrics.verification_pages,
                metrics.verification_location_calls,
                metrics.verification_unlocated,
                metrics.verification_ambiguous,
                metrics.verification_crop_limit,
                metrics.verification_target_ocr_calls,
                metrics.verification_legacy_reused,
            )

    async def _supplement_page(
        self, page: PageResult, candidates: _PageCrops, path: Path, *, is_image: bool
    ) -> list[PageCredential]:
        page_reads = self.detector.read(
            "\n".join(content.text for content in page.page_ocr_contents or []), source="page_ocr"
        )
        page_results = [region.result() for region in merge_reads(page_reads, [])]
        initial_crops = _within_page(page, candidates.crops)
        page_sides = _mainland_sides(page_results)
        complete = bool(page_results) and all(not result.needs_review for result in page_results)
        enough_crops = len(initial_crops) <= len(page_results)
        verification_backs = []
        if (
            complete
            and initial_crops
            and self._can_verify()
            and self.settings.page_ocr_verification_max_crops_per_page
        ):
            verification_backs = _unlocated_page_backs(page_results)
        if complete and enough_crops and page_sides == {"front", "back"}:
            if verification_backs:
                await self._verify_page_backs(
                    page.page_num, verification_backs, initial_crops, candidates.legacy_cards
                )
            return page_results

        visibility = await self._check_visibility(path, page.page_num, is_image=is_image)
        if (
            complete
            and enough_crops
            and not visibility.uncovered(page_sides)
            and not visibility.multiple
        ):
            if verification_backs:
                await self._verify_page_backs(
                    page.page_num,
                    verification_backs,
                    initial_crops,
                    candidates.legacy_cards,
                )
            return page_results

        self.metrics.fallback_pages += 1
        crop_reads = await self._read_crops(page.page_num, initial_crops, candidates.legacy_cards)
        can_verify = self._can_verify()
        crops_by_bbox = {crop.bbox: crop for crop in initial_crops} if can_verify else {}
        results = [
            region.result()
            for region in merge_reads(
                page_reads,
                crop_reads,
                multiple_visible=visibility.multiple,
            )
        ]
        reported_sides = _mainland_sides(results)
        required_fields_unread = not results or any(
            (not result.conflicts and not result.fields.model_dump(exclude_none=True))
            or any(warning.startswith("missing_") for warning in result.validation.warnings)
            for result in results
        )
        # Absence needs affirmative evidence. An inconclusive vote does not
        # rule out the opposite side on a page OCR read that found no card text.
        unresolved_other_side = not page_reads and (
            reported_sides == {"front"}
            and visibility.back is None
            or reported_sides == {"back"}
            and visibility.front is None
        )
        likely_false_positive = (
            not results
            and visibility.subtype == "unknown"
            and visibility.front is False
            and visibility.back is False
        )
        if (
            not likely_false_positive
            and (
                required_fields_unread
                or visibility.uncovered(reported_sides)
                or unresolved_other_side
            )
            and self._can_recheck()
        ):
            low_crops = await self._recheck(page.page_num, path, is_image=is_image)
            existing = [crop.bbox for crop in initial_crops]
            new_crops = [
                crop
                for crop in _within_page(page, low_crops)
                if not any(overlaps_existing(crop.bbox, box) for box in existing)
            ]
            crop_reads.extend(await self._read_crops(page.page_num, new_crops, None))
            if can_verify:
                crops_by_bbox.update((crop.bbox, crop) for crop in new_crops)
            results = [
                region.result()
                for region in merge_reads(
                    page_reads,
                    crop_reads,
                    multiple_visible=visibility.multiple,
                )
            ]

        if crops_by_bbox:
            await self._verify_located_fields(page.page_num, results, crops_by_bbox)
        if (
            can_verify
            and self.settings.page_ocr_verification_max_crops_per_page > 0
            and visibility.multiple
        ):
            # Keep recovering independently readable cards on multi-card pages.
            # Only the remaining page-only candidates lack a unique association.
            unresolved = _unlocated_page_backs(results)
            if unresolved:
                self._record_ambiguous(unresolved)

        # Geometry orders the located entries. Preserve the OCR sequence for
        # entries without any region evidence.
        located = iter(
            sorted(
                (
                    (reading_order(result.bbox), index, result)
                    for index, result in enumerate(results)
                    if result.bbox is not None
                ),
            )
        )
        return [next(located)[2] if result.bbox is not None else result for result in results] or [
            unknown_credential()
        ]

    def _can_verify(self) -> bool:
        return (
            self.settings.page_ocr_credential_verification_enabled
            and self.metrics.verification_pages < self.settings.page_ocr_verification_max_pages
        )

    async def _verify_page_backs(
        self,
        page_num: int,
        results: list[PageCredential],
        crops: list[Crop],
        legacy_cards: list[RecognizedIdCard] | None,
    ) -> None:
        if len(results) != 1:
            self._record_ambiguous(results)
            return

        [result] = results
        period = result.fields.valid_period
        assert period is not None
        if len(crops) > self.settings.page_ocr_verification_max_crops_per_page:
            # A partial scan cannot establish uniqueness across the entire candidate set.
            self.metrics.verification_crop_limit += 1
            self.metrics.verification_unlocated += 1
            self._record_verification(result, CredentialFieldVerification(decision="unlocated"))
            return

        target: tuple[Crop, CredentialFieldVerification] | None = None
        for index, crop in enumerate(crops):
            image = await self._verification_image(crop)
            if index == 0:
                self.metrics.verification_pages += 1
            self.metrics.verification_calls += 1
            self.metrics.verification_location_calls += 1
            started = time.perf_counter()
            try:
                vote = await self.classifier.verify_credential_crop(
                    image, period, page_num=page_num, on_retry=self.metrics.retry_verification
                )
            finally:
                self.metrics.verification_ms += (time.perf_counter() - started) * 1000
            if vote.card_face == "both" or (vote.card_face == "back" and target is not None):
                self._record_ambiguous(results)
                return
            if vote.card_face == "back":
                target = crop, vote.valid_period

        if target is None:
            self.metrics.verification_unlocated += 1
            self._record_verification(result, CredentialFieldVerification(decision="unlocated"))
            return

        crop, verification = target
        result.bbox = crop.bbox
        self._record_verification(result, verification)
        if verification.decision == "mismatch":
            await self._recheck_valid_period(page_num, result, crop, legacy_cards)

    async def _recheck_valid_period(
        self,
        page_num: int,
        result: PageCredential,
        crop: Crop,
        legacy_cards: list[RecognizedIdCard] | None,
    ) -> None:
        legacy = next((card for card in legacy_cards or [] if card.bbox == crop.bbox), None)
        if legacy is None:
            self.metrics.verification_target_ocr_calls += 1
            text = await self._ocr_crop_text(
                page_num, crop, on_retry=self.metrics.retry_verification
            )
            kind: CredentialType = "mainland_id_card"
        else:
            self.metrics.verification_legacy_reused += 1
            text = legacy.raw_text
            kind = "mainland_id_card" if legacy.choice == "id_card" else "offshore_id_card"
        if not text.strip():
            _LOGGER.warning(
                "credential_fallback request_id=%s empty_crop_text page=%d",
                self.request_id,
                page_num,
            )
        reads = self.detector.read(text, source="crop_ocr", bbox=crop.bbox, credential_type=kind)
        if (
            len(reads) == 1
            and reads[0].side == "back"
            and reads[0].credential_type == "mainland_id_card"
        ):
            merge_valid_period_recheck(result, reads[0])

    async def _verify_located_fields(
        self, page_num: int, results: list[PageCredential], crops_by_bbox: dict[BBox, Crop]
    ) -> None:
        verified_page = False
        for result in results:
            period = result.fields.valid_period
            if (
                result.credential_type != "mainland_id_card"
                or result.card_side != "back"
                or result.verification_status not in {"single_read_unverified", "cross_checked"}
                or not period
                or result.bbox is None
                or result.bbox not in crops_by_bbox
            ):
                continue
            period_sources = {item.source for item in result.field_sources.get("valid_period", [])}
            if len(period_sources) != 1:
                continue
            crop = crops_by_bbox.pop(result.bbox)
            if not crop.has_single_face_shape():
                continue
            image = await self._verification_image(crop)
            if not verified_page:
                self.metrics.verification_pages += 1
                verified_page = True
            await self._verify_valid_period(page_num, result, image, period)

    async def _verify_valid_period(
        self, page_num: int, result: PageCredential, image: str, period: str
    ) -> None:
        questions = {
            "valid_period": (
                f"核对图中唯一一张中国大陆居民身份证国徽面的有效期限与候选值「{period}」。"
                "逐字符比较起止日期或长期，顺序须一致，忽略日期分隔符和空格。"
                "只按图中可见字符判断，不按证件规则推断，不参照其他日期。"
                "如果无法确认是唯一单面国徽面、有多张卡面或有效期限无法辨认，选 unclear。"
            ),
        }
        self.metrics.verification_calls += 1
        started = time.perf_counter()
        try:
            answers = await self.classifier.verify_credential_fields(
                image,
                questions,
                page_num=page_num,
                on_retry=self.metrics.retry_verification,
            )
        finally:
            self.metrics.verification_ms += (time.perf_counter() - started) * 1000
        self._record_verification(result, answers["valid_period"])

    async def _verification_image(self, crop: Crop) -> str:
        jpeg = await asyncio.to_thread(
            crop.verification_jpeg, self.settings.page_ocr_verification_max_image_side
        )
        return image_data_url("image/jpeg", jpeg)

    def _record_verification(
        self, result: PageCredential, evidence: CredentialFieldVerification
    ) -> None:
        result.field_verifications = {"valid_period": evidence}
        decision = evidence.decision
        if decision in {"mismatch", "unclear", "ambiguous"}:
            result.needs_review = True
        if decision == "match":
            self.metrics.verification_match += 1
        elif decision == "mismatch":
            self.metrics.verification_mismatch += 1
        elif decision == "unclear":
            self.metrics.verification_unclear += 1

    def _record_ambiguous(self, results: list[PageCredential]) -> None:
        self.metrics.verification_ambiguous += 1
        for result in results:
            self._record_verification(result, CredentialFieldVerification(decision="ambiguous"))

    async def _check_visibility(
        self, path: Path, page_num: int, *, is_image: bool
    ) -> CredentialVisibility:
        max_side = self.settings.page_ocr_classification_max_image_side

        def prepare() -> bytes:
            if is_image:
                return read_page_image(path, max_image_side=max_side)
            return render_pdf_page(
                path, page_num, dpi=self.settings.page_ocr_render_dpi, max_image_side=max_side
            )

        rendered = await finish_in_thread(prepare)
        self.metrics.credential_visibility_calls += 1
        return await self.classifier.classify_credential_visibility(
            image_data_url("image/jpeg", rendered), page_num=page_num, on_retry=self.metrics.retry
        )

    async def _read_crops(
        self, page_num: int, crops: list[Crop], legacy_cards: list[RecognizedIdCard] | None
    ) -> list[CredentialRead]:
        legacy = {card.bbox: card for card in legacy_cards or []}
        reads: list[CredentialRead] = []
        for crop in crops:
            if legacy_cards is not None:
                card = legacy.get(crop.bbox)
            else:
                card = await self._recognize_crop(page_num, crop)
            if card is None:
                continue
            if not card.raw_text.strip():
                _LOGGER.warning(
                    "credential_fallback request_id=%s empty_crop_text page=%d",
                    self.request_id,
                    page_num,
                )
            kind: CredentialType = (
                "mainland_id_card" if card.choice == "id_card" else "offshore_id_card"
            )
            reads.extend(
                self.detector.read(
                    card.raw_text, source="crop_ocr", bbox=crop.bbox, credential_type=kind
                )
            )
        return reads

    async def _recognize_crop(self, page_num: int, crop: Crop) -> RecognizedIdCard | None:
        thumbnail = await asyncio.to_thread(
            crop.classifier_jpeg, self.settings.systemone_max_image_side
        )
        self.metrics.fallback_crop_classified += 1
        started = time.perf_counter()
        try:
            choice = await self.classifier.classify(
                image_data_url("image/jpeg", thumbnail), on_retry=self.metrics.retry
            )
        finally:
            self.metrics.fallback_crop_classification_ms += (time.perf_counter() - started) * 1000
        if choice is None:
            return None
        text = await self._ocr_crop_text(page_num, crop)
        return RecognizedIdCard(crop.bbox, choice.choice, choice.confidence, text)

    async def _ocr_crop_text(
        self, page_num: int, crop: Crop, *, on_retry: Callable[[], None] | None = None
    ) -> str:
        self.metrics.fallback_crop_ocr_calls += 1
        started = time.perf_counter()
        try:
            return await self.ocr.recognize_credential_crop(
                image_data_url(crop.mime_type, crop.content),
                page_num=page_num,
                on_retry=on_retry if on_retry is not None else self.metrics.retry,
            )
        finally:
            self.metrics.fallback_crop_ocr_ms += (time.perf_counter() - started) * 1000

    def _can_recheck(self) -> bool:
        return (
            self.settings.use_layout_detection
            and self.settings.layout_threshold > self.settings.page_ocr_fallback_layout_threshold
            and self.metrics.low_threshold_layout_calls < self.settings.page_ocr_fallback_max_pages
        )

    async def _recheck(self, page_num: int, path: Path, *, is_image: bool) -> list[Crop]:
        content = await finish_in_thread(
            path.read_bytes if is_image else lambda: read_pdf_page(path, page_num)
        )
        threshold = self.settings.page_ocr_fallback_layout_threshold
        self.metrics.low_threshold_layout_calls += 1
        started = time.perf_counter()
        try:
            async with asyncio.timeout(self.settings.page_ocr_fallback_layout_timeout_seconds):
                if is_image:
                    raw_page = await self.paddlex.parse_image(
                        content, layout_threshold=threshold, on_retry=self.metrics.retry
                    )
                else:
                    raw_page = await self.paddlex.parse_pdf_page(
                        content, page_num, layout_threshold=threshold, on_retry=self.metrics.retry
                    )
        except PaddleXError as exc:
            raise PaddleXError(exc.safe_message) from None
        except TimeoutError:
            raise PaddleXError(f"第 {page_num} 页低阈值布局请求超时") from None
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            self.metrics.low_threshold_layout_ms += elapsed_ms
            _LOGGER.info(
                "credential_fallback request_id=%s page=%d low_threshold_layout_ms=%.1f",
                self.request_id,
                page_num,
                elapsed_ms,
            )
        return await asyncio.to_thread(credential_crops, raw_page, self.settings)


def _mainland_sides(results: list[PageCredential]) -> set[CredentialSide]:
    return {
        result.card_side
        for result in results
        if result.credential_type == "mainland_id_card" and result.card_side != "unknown"
    }


def _unlocated_page_backs(results: list[PageCredential]) -> list[PageCredential]:
    return [
        result
        for result in results
        if result.credential_type == "mainland_id_card"
        and result.card_side == "back"
        and result.bbox is None
        and result.source == "page_ocr"
        and result.fields.valid_period
    ]


def _within_page(page: PageResult, crops: list[Crop]) -> list[Crop]:
    if page.image_width <= 0 or page.image_height <= 0:
        return []
    return [crop for crop in crops if _inside(crop.bbox, page.image_width, page.image_height)]


def _inside(box: BBox, width: int, height: int) -> bool:
    x0, y0, x1, y1 = box
    return 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
