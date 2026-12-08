from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from math import isfinite
from pathlib import Path
from threading import Lock

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

from pdf_parser.errors import InvalidPdfError
from pdf_parser.ingestion.image import encode_page_jpeg

# PDFium requires serialized calls across threads, even for separate documents.
_PDFIUM_LOCK = Lock()
_PDF_READ_ERRORS = (OSError, PdfReadError, KeyError, TypeError, ValueError)


@dataclass(frozen=True)
class PdfPart:
    content: bytes
    first_page: int
    page_count: int


def read_pdf_parts(path: Path, *, part_count: int) -> list[PdfPart]:
    """Read a PDF intact or divide it into balanced, contiguous page ranges."""
    if part_count < 1:
        raise ValueError("part_count must be positive")

    try:
        with path.open("rb") as stream:
            reader = PdfReader(stream)
            page_count = _validate_pdf(reader)
            part_count = min(part_count, page_count)
            if part_count == 1:
                stream.seek(0)
                return [PdfPart(stream.read(), first_page=1, page_count=page_count)]

            base_size, remainder = divmod(page_count, part_count)
            parts: list[PdfPart] = []
            start = 0
            for index in range(part_count):
                size = base_size + int(index < remainder)
                stop = start + size
                parts.append(PdfPart(_write_pages(reader, start, stop), start + 1, size))
                start = stop
            return parts
    except _PDF_READ_ERRORS as exc:
        raise InvalidPdfError(f"无法读取 PDF：{path}") from exc


def count_pdf_pages(path: Path) -> int:
    try:
        return _validate_pdf(PdfReader(path))
    except _PDF_READ_ERRORS as exc:
        raise InvalidPdfError(f"无法读取 PDF：{path}") from exc


def render_pdf_page(path: Path, page_num: int, *, dpi: int, max_image_side: int) -> bytes:
    """Rasterize one original page with its PDF rotation applied."""
    from pypdfium2 import PdfDocument, PdfiumError

    if page_num < 1:
        raise InvalidPdfError("PDF 页码必须从 1 开始")
    try:
        with _PDFIUM_LOCK, PdfDocument(path, password="") as document:
            with closing(document[page_num - 1]) as page:
                width, height = page.get_size()
                if not (isfinite(width) and isfinite(height) and min(width, height) > 0):
                    raise InvalidPdfError(f"PDF 第 {page_num} 页尺寸无效")
                scale = min(dpi / 72, max_image_side / max(width, height))
                with closing(page.render(scale=scale)) as bitmap:
                    image = bitmap.to_pil().copy()
        with image:
            return encode_page_jpeg(image)
    except (IndexError, OSError, OverflowError, PdfiumError, ValueError):
        raise InvalidPdfError(f"无法渲染 PDF 第 {page_num} 页") from None


def read_pdf_page(path: Path, page_num: int) -> bytes:
    """Extract one source page, preserving rotation and original page geometry."""
    try:
        with path.open("rb") as stream:
            reader = PdfReader(stream)
            if not 1 <= page_num <= _validate_pdf(reader):
                raise InvalidPdfError(f"PDF 页码超出范围：{page_num}")
            return _write_pages(reader, page_num - 1, page_num)
    except _PDF_READ_ERRORS:
        raise InvalidPdfError(f"无法读取 PDF 第 {page_num} 页") from None


def iter_pdf_pages(path: Path) -> Iterator[tuple[int, bytes]]:
    """Yield one self-contained PDF per page using 1-based page numbers."""
    try:
        reader = PdfReader(path)
        page_count = _validate_pdf(reader)
        for page_index in range(page_count):
            yield page_index + 1, _write_pages(reader, page_index, page_index + 1)
    except _PDF_READ_ERRORS as exc:
        raise InvalidPdfError(f"无法读取 PDF：{path}") from exc


def _write_pages(reader: PdfReader, start: int, stop: int) -> bytes:
    writer = PdfWriter()
    for page_index in range(start, stop):
        writer.add_page(reader.pages[page_index])
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _validate_pdf(reader: PdfReader) -> int:
    if reader.is_encrypted and reader.decrypt("") == 0:
        raise InvalidPdfError("PDF 已加密，请先解除密码保护")
    page_count = len(reader.pages)
    if page_count == 0:
        raise InvalidPdfError("PDF 不包含任何页面")
    return page_count
