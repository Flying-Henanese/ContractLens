from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from itertools import islice
from pathlib import Path
from typing import Any, Protocol

import httpx

from pdf_parser._async import gather_cancel_on_failure
from pdf_parser.clients.paddlex import PaddleXClient
from pdf_parser.config import Settings
from pdf_parser.errors import InvalidImageError, PaddleXError
from pdf_parser.id_card_ocr import IdCardEnhancer
from pdf_parser.ingestion.image import detect_image_format
from pdf_parser.ingestion.pdf import PdfPart, count_pdf_pages, iter_pdf_pages, read_pdf_parts
from pdf_parser.models import PageResult, ParseResponse, ResultData
from pdf_parser.normalization.paddlex import normalize_page
from pdf_parser.page_ocr import PageOcrEnhancer

ProgressCallback = Callable[[int, int], None]


class PageClient(Protocol):
    async def parse_pdf_page(self, page_pdf: bytes, page_num: int) -> dict[str, Any]: ...
    async def parse_image(self, image: bytes) -> dict[str, Any]: ...


async def parse_with_page_ocr(
    path: Path,
    settings: Settings,
    parse_document: Callable[[], Awaitable[ParseResponse]],
    *,
    is_image: bool,
) -> ParseResponse:
    async def parse_layout() -> ParseResponse:
        try:
            return await parse_document()
        except PaddleXError as exc:
            raise PaddleXError(exc.safe_message) from None

    async with httpx.AsyncClient(trust_env=settings.trust_env) as client:
        enhancer = PageOcrEnhancer(settings, client)
        layout = asyncio.create_task(parse_layout())
        page_ocr = asyncio.create_task(enhancer.recognize_document(path, is_image=is_image))
        await gather_cancel_on_failure(layout, page_ocr)

    response = layout.result()
    pages = response.data.doc_recognize_result
    extracted = page_ocr.result()
    if len(extracted) != len(pages) or extracted.keys() != {page.page_num for page in pages}:
        raise PaddleXError("常规版面解析与页级 OCR 的页码不一致")
    for page in pages:
        result = extracted[page.page_num]
        page.page_labels = result.labels
        page.page_ocr_contents = result.contents
    return response


async def parse_pdf(
    path: Path,
    settings: Settings | None = None,
    progress: ProgressCallback | None = None,
    client: PageClient | None = None,
) -> ParseResponse:
    settings = settings or Settings()
    total_pages = count_pdf_pages(path)
    pages = iter_pdf_pages(path)

    async with _id_card_enhancer(settings) as enhancer:
        if client is not None:
            page_results = await _parse_pages(
                pages, total_pages, settings, client, progress, enhancer
            )
        else:
            async with PaddleXClient(settings) as paddlex:
                page_results = await _parse_pages(
                    pages, total_pages, settings, paddlex, progress, enhancer
                )

    return ParseResponse(data=ResultData(doc_recognize_result=page_results))


async def parse_pdf_whole(path: Path, settings: Settings) -> ParseResponse:
    return await _parse_pdf_parts(path, settings, part_count=1)


async def parse_pdf_split(path: Path, settings: Settings) -> ParseResponse:
    return await _parse_pdf_parts(path, settings, part_count=4)


async def _parse_pdf_parts(path: Path, settings: Settings, *, part_count: int) -> ParseResponse:
    parts = read_pdf_parts(path, part_count=part_count)
    async with _id_card_enhancer(settings) as enhancer, PaddleXClient(settings) as client:
        part_results = await gather_cancel_on_failure(
            *(_parse_pdf_part(client, part, enhancer) for part in parts)
        )
    return ParseResponse(
        data=ResultData(doc_recognize_result=[page for pages in part_results for page in pages])
    )


async def parse_image(
    path: Path,
    settings: Settings | None = None,
    progress: ProgressCallback | None = None,
    client: PageClient | None = None,
) -> ParseResponse:
    try:
        image = path.read_bytes()
    except OSError as exc:
        raise InvalidImageError(f"Unable to read image: {path}") from exc
    if detect_image_format(image) is None:
        raise InvalidImageError("Unsupported or invalid image file")

    settings = settings or Settings()
    started_at = time.perf_counter()
    async with _id_card_enhancer(settings) as enhancer:
        if client is not None:
            raw_page = await client.parse_image(image)
        else:
            async with PaddleXClient(settings) as paddlex:
                raw_page = await paddlex.parse_image(image)
        page_result = await _normalize(raw_page, 1, started_at, enhancer)

    if progress:
        progress(1, 1)
    return ParseResponse(data=ResultData(doc_recognize_result=[page_result]))


async def _parse_pages(
    pages: Iterator[tuple[int, bytes]],
    total_pages: int,
    settings: Settings,
    client: PageClient,
    progress: ProgressCallback | None,
    enhancer: IdCardEnhancer | None,
) -> list[PageResult]:
    results: list[PageResult] = []
    while batch := list(islice(pages, settings.concurrency)):
        parsed = await gather_cancel_on_failure(
            *(_parse_one(client, page_num, page_pdf, enhancer) for page_num, page_pdf in batch)
        )
        results.extend(parsed)
        if progress:
            progress(len(results), total_pages)
    results.sort(key=lambda page: page.page_num)
    return results


async def _parse_one(
    client: PageClient, page_num: int, page_pdf: bytes, enhancer: IdCardEnhancer | None
) -> PageResult:
    started_at = time.perf_counter()
    raw_page = await client.parse_pdf_page(page_pdf, page_num)
    return await _normalize(raw_page, page_num, started_at, enhancer)


async def _parse_pdf_part(
    client: PaddleXClient, part: PdfPart, enhancer: IdCardEnhancer | None
) -> list[PageResult]:
    started_at = time.perf_counter()
    raw_pages = await client.parse_pdf_pages(
        part.content, first_page=part.first_page, page_count=part.page_count
    )
    if enhancer is not None:
        return await gather_cancel_on_failure(
            *(
                _normalize(raw_page, page_num, started_at, enhancer)
                for page_num, raw_page in enumerate(raw_pages, start=part.first_page)
            )
        )
    return [
        normalize_page(raw_page, page_num, started_at)
        for page_num, raw_page in enumerate(raw_pages, start=part.first_page)
    ]


async def _normalize(
    raw_page: dict[str, Any],
    page_num: int,
    started_at: float,
    enhancer: IdCardEnhancer | None,
) -> PageResult:
    cards = await enhancer.recognize_page(raw_page) if enhancer is not None else None
    return normalize_page(raw_page, page_num, started_at, id_cards=cards)


@asynccontextmanager
async def _id_card_enhancer(settings: Settings) -> AsyncIterator[IdCardEnhancer | None]:
    if not settings.id_card_enabled:
        yield None
        return
    async with httpx.AsyncClient(trust_env=settings.trust_env) as client:
        yield IdCardEnhancer(settings, client)
