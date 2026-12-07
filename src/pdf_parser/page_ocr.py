from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar
from uuid import uuid4

import httpx

from pdf_parser._async import gather_cancel_on_failure
from pdf_parser.clients.systemone import SystemOneClient
from pdf_parser.clients.vlm import VlmOcrClient
from pdf_parser.config import Settings
from pdf_parser.ingestion.image import prepare_page_image, read_page_image
from pdf_parser.ingestion.pdf import count_pdf_pages, render_pdf_page
from pdf_parser.models import PageLabel, PageOcrContent

_LOGGER = logging.getLogger("uvicorn.error.pdf_parser.page_ocr")
_T = TypeVar("_T")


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
    blank_results: int = 0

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

    async def recognize_document(self, path: Path, *, is_image: bool) -> dict[int, PageOcrResult]:
        started = time.perf_counter()
        page_count = 0
        results: dict[int, PageOcrResult] = {}
        try:
            page_count = 1 if is_image else await _finish_in_thread(lambda: count_pdf_pages(path))
            pending = iter(range(1, page_count + 1))

            async def consume_pages() -> None:
                for page_num in pending:
                    results[page_num] = await self._recognize_page(
                        path, page_num, is_image=is_image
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
                "classifier_retries=%d ocr_retries=%d blank_results=%d elapsed_ms=%.1f",
                self.request_id,
                page_count,
                metrics.classified,
                metrics.hits,
                metrics.ocr_calls,
                metrics.classifier_retries,
                metrics.ocr_retries,
                metrics.blank_results,
                (time.perf_counter() - started) * 1000,
            )

    async def _recognize_page(self, path: Path, page_num: int, *, is_image: bool) -> PageOcrResult:
        async with self.render_slots:
            started = time.perf_counter()
            classification_jpeg, ocr_jpeg = await _finish_in_thread(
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
        self.metrics.classified += 1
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
            text = await self.ocr.recognize_page(
                _image_url(ocr_jpeg), page_num=page_num, on_retry=self.metrics.retry_ocr
            )
        _LOGGER.info(
            "page_ocr request_id=%s page=%d ocr_ms=%.1f",
            self.request_id,
            page_num,
            (time.perf_counter() - started) * 1000,
        )
        if not text.strip():
            self.metrics.blank_results += 1
            _LOGGER.warning("page_ocr request_id=%s empty_text page=%d", self.request_id, page_num)
            return PageOcrResult(labels, [])
        return PageOcrResult(labels, [PageOcrContent(text=text)])

    def _prepare_page(self, path: Path, page_num: int, *, is_image: bool) -> tuple[bytes, bytes]:
        classifier_side = self.settings.page_ocr_classification_max_image_side
        ocr_side = self.settings.page_ocr_max_image_side
        render_side = max(classifier_side, ocr_side)
        if is_image:
            rendered = read_page_image(path, max_image_side=render_side)
        else:
            rendered = render_pdf_page(
                path, page_num, dpi=self.settings.page_ocr_render_dpi, max_image_side=render_side
            )
        if classifier_side == ocr_side:
            return rendered, rendered
        resized = prepare_page_image(rendered, max_image_side=min(classifier_side, ocr_side))
        if classifier_side < ocr_side:
            return resized, rendered
        return rendered, resized


def _image_url(jpeg: bytes) -> str:
    return f"data:image/jpeg;base64,{base64.b64encode(jpeg).decode('ascii')}"


async def _finish_in_thread(work: Callable[[], _T]) -> _T:
    task = asyncio.create_task(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # The upload directory must outlive a worker that still needs the input.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise
