from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import httpx
from PIL import Image

from pdf_parser._async import finish_in_thread, gather_cancel_on_failure
from pdf_parser.clients.systemone import SystemOneClient
from pdf_parser.clients.vlm import VlmOcrClient
from pdf_parser.config import Settings
from pdf_parser.errors import VlmOcrError, VlmOcrRepetitiveTruncationError
from pdf_parser.ingestion.image import prepare_page_image, read_page_image
from pdf_parser.ingestion.pdf import count_pdf_pages, render_pdf_page
from pdf_parser.models import PageLabel, PageOcrContent

_LOGGER = logging.getLogger("uvicorn.error.pdf_parser.page_ocr")
_OCR_RECOVERY_MAX_IMAGE_SIDE = 1800


@dataclass(frozen=True)
class PageOcrResult:
    labels: list[PageLabel]
    contents: list[PageOcrContent]


@dataclass
class _PageOcrMetrics:
    classified: int = 0
    hits: int = 0
    ocr_calls: int = 0
    classifier_retries: int = 0
    ocr_retries: int = 0
    ocr_recoveries: int = 0
    blank_results: int = 0
    classification_ms: float = 0
    ocr_ms: float = 0

    def retry_classification(self) -> None:
        self.classifier_retries += 1

    def retry_ocr(self) -> None:
        self.ocr_retries += 1


class PageOcrEnhancer:
    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.classifier = SystemOneClient(settings, client)
        self.ocr = VlmOcrClient(settings, client)
        self.render_slots = asyncio.Semaphore(settings.page_ocr_render_concurrency)
        self.classification_slots = asyncio.Semaphore(settings.page_ocr_classification_concurrency)
        self.ocr_slots = asyncio.Semaphore(settings.page_ocr_concurrency)
        self.metrics = _PageOcrMetrics()
        self.request_id = uuid4().hex

    async def recognize_document(
        self,
        path: Path,
        *,
        is_image: bool,
        on_classified: Callable[[int, list[PageLabel]], None] | None = None,
    ) -> dict[int, PageOcrResult]:
        started = time.perf_counter()
        page_count = 0
        results: dict[int, PageOcrResult] = {}
        try:
            page_count = 1 if is_image else await finish_in_thread(lambda: count_pdf_pages(path))
            pending = iter(range(1, page_count + 1))

            async def consume_pages() -> None:
                for page_num in pending:
                    results[page_num] = await self._recognize_page(
                        path, page_num, is_image=is_image, on_classified=on_classified
                    )

            workers = min(
                page_count,
                self.settings.page_ocr_classification_concurrency
                + self.settings.page_ocr_concurrency,
            )
            await gather_cancel_on_failure(*(consume_pages() for _ in range(workers)))
            return results
        finally:
            metrics = self.metrics
            _LOGGER.info(
                "page_ocr request_id=%s pages=%d classified=%d hits=%d ocr_calls=%d "
                "classifier_retries=%d ocr_retries=%d blank_results=%d classification_ms=%.1f "
                "ocr_ms=%.1f elapsed_ms=%.1f ocr_recoveries=%d",
                self.request_id,
                page_count,
                metrics.classified,
                metrics.hits,
                metrics.ocr_calls,
                metrics.classifier_retries,
                metrics.ocr_retries,
                metrics.blank_results,
                metrics.classification_ms,
                metrics.ocr_ms,
                (time.perf_counter() - started) * 1000,
                metrics.ocr_recoveries,
            )

    async def _recognize_page(
        self,
        path: Path,
        page_num: int,
        *,
        is_image: bool,
        on_classified: Callable[[int, list[PageLabel]], None] | None,
    ) -> PageOcrResult:
        async with self.render_slots:
            started = time.perf_counter()
            classification_jpeg, ocr_jpeg = await finish_in_thread(
                lambda: self._prepare_page(path, page_num, is_image=is_image)
            )
            render_ms = (time.perf_counter() - started) * 1000
        async with self.classification_slots:
            started = time.perf_counter()
            labels = await self.classifier.classify_page(
                _image_url(classification_jpeg),
                page_num=page_num,
                on_retry=self.metrics.retry_classification,
            )
            classification_ms = (time.perf_counter() - started) * 1000
        self.metrics.classification_ms += classification_ms
        self.metrics.classified += 1
        if on_classified is not None:
            on_classified(page_num, labels)
        _LOGGER.info(
            "page_ocr request_id=%s page=%d render_ms=%.1f classification_ms=%.1f labels=%d",
            self.request_id,
            page_num,
            render_ms,
            classification_ms,
            len(labels),
        )
        if not labels:
            return PageOcrResult([], [])

        self.metrics.hits += 1
        async with self.ocr_slots:
            self.metrics.ocr_calls += 1
            started = time.perf_counter()
            text = await self._recognize_with_recovery(path, page_num, ocr_jpeg, is_image=is_image)
        ocr_ms = (time.perf_counter() - started) * 1000
        self.metrics.ocr_ms += ocr_ms
        _LOGGER.info(
            "page_ocr request_id=%s page=%d ocr_ms=%.1f",
            self.request_id,
            page_num,
            ocr_ms,
        )
        if not text.strip():
            self.metrics.blank_results += 1
            _LOGGER.warning("page_ocr request_id=%s empty_text page=%d", self.request_id, page_num)
            return PageOcrResult(labels, [])
        return PageOcrResult(labels, [PageOcrContent(text=text)])

    async def _recognize_with_recovery(
        self, path: Path, page_num: int, jpeg: bytes, *, is_image: bool
    ) -> str:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.page_ocr_timeout_seconds
        try:
            return await self.ocr.recognize_page(
                _image_url(jpeg), page_num=page_num, on_retry=self.metrics.retry_ocr
            )
        except VlmOcrRepetitiveTruncationError:
            initial_side = _jpeg_long_side(jpeg)
            if initial_side <= _OCR_RECOVERY_MAX_IMAGE_SIDE:
                raise
            try:
                async with asyncio.timeout_at(deadline):
                    async with self.render_slots:
                        resized = await finish_in_thread(
                            lambda: self._render_page(
                                path, page_num, _OCR_RECOVERY_MAX_IMAGE_SIDE, is_image=is_image
                            )
                        )
                    if _jpeg_long_side(resized) >= initial_side:
                        raise
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise TimeoutError
                    self.metrics.ocr_recoveries += 1
                    _LOGGER.info(
                        "page_ocr request_id=%s page=%d ocr_recovery_max_image_side=%d",
                        self.request_id,
                        page_num,
                        _OCR_RECOVERY_MAX_IMAGE_SIDE,
                    )
                    return await self.ocr.recognize_page(
                        _image_url(resized),
                        page_num=page_num,
                        on_retry=self.metrics.retry_ocr,
                        recovery_timeout=remaining,
                    )
            except TimeoutError:
                raise VlmOcrError(f"第 {page_num} 页整页 OCR 缩图恢复请求超时") from None

    def _prepare_page(self, path: Path, page_num: int, *, is_image: bool) -> tuple[bytes, bytes]:
        classifier_side = self.settings.page_ocr_classification_max_image_side
        ocr_side = self.settings.page_ocr_max_image_side
        rendered = self._render_page(
            path, page_num, max(classifier_side, ocr_side), is_image=is_image
        )
        if classifier_side == ocr_side:
            return rendered, rendered
        resized = prepare_page_image(rendered, max_image_side=min(classifier_side, ocr_side))
        if classifier_side < ocr_side:
            return resized, rendered
        return rendered, resized

    def _render_page(
        self, path: Path, page_num: int, max_image_side: int, *, is_image: bool
    ) -> bytes:
        if is_image:
            return read_page_image(path, max_image_side=max_image_side)
        return render_pdf_page(
            path, page_num, dpi=self.settings.page_ocr_render_dpi, max_image_side=max_image_side
        )


def _image_url(jpeg: bytes) -> str:
    return f"data:image/jpeg;base64,{base64.b64encode(jpeg).decode('ascii')}"


def _jpeg_long_side(jpeg: bytes) -> int:
    with Image.open(BytesIO(jpeg)) as image:
        return max(image.size)
