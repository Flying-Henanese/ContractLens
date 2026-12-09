from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal, Protocol

import httpx
from fastapi import FastAPI, File, HTTPException, Query, UploadFile, status

from pdf_parser.config import Settings
from pdf_parser.credential_fallback import CredentialCandidates
from pdf_parser.errors import (
    InvalidImageError,
    InvalidPdfError,
    PaddleXError,
    SystemOneError,
    VlmOcrError,
)
from pdf_parser.ingestion.image import detect_image_format
from pdf_parser.models import ParseResponse
from pdf_parser.service import (
    parse_image,
    parse_pdf,
    parse_pdf_split,
    parse_pdf_whole,
    parse_with_page_ocr,
)

DOCUMENT_TIMEOUT_SECONDS = 1200.0
RECEIPT_TIMEOUT_SECONDS = 1200.0

_DOCUMENT_PDF_SUFFIXES = {".pdf"}
_DOCUMENT_PDF_CONTENT_TYPES = {"application/pdf", "application/octet-stream"}
_IMAGE_CONTENT_TYPES_BY_SUFFIX = {
    ".bmp": "image/bmp",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
}
_RECEIPT_SUFFIXES = _DOCUMENT_PDF_SUFFIXES | set(_IMAGE_CONTENT_TYPES_BY_SUFFIX)
_RECEIPT_CONTENT_TYPES = _DOCUMENT_PDF_CONTENT_TYPES | set(_IMAGE_CONTENT_TYPES_BY_SUFFIX.values())
IdCardOcrQuery = Annotated[bool | None, Query(description="是否开启身份证与境外证件二次识别")]
PageOcrQuery = Annotated[bool | None, Query(description="是否开启页级证件分类与整页 OCR")]
CredentialFallbackQuery = Annotated[
    bool | None, Query(description="页级 OCR 命中后是否按需补读实体证件")
]
CredentialVerificationQuery = Annotated[
    bool | None, Query(description="是否用裁图定位身份证国徽面并视觉复核有效期限")
]
CredentialSegmentationQuery = Annotated[
    bool, Query(description="是否按明确边界拆分整页 OCR 中的证件文本")
]

app = FastAPI(
    title="PDF Parser API",
    version="0.1.0",
    description="基于远端 PaddleX Pipeline 的同步文档与票据识别接口。",
)
app.state.document_timeout_seconds = DOCUMENT_TIMEOUT_SECONDS
app.state.receipt_timeout_seconds = RECEIPT_TIMEOUT_SECONDS


@app.post(
    "/api/v1/documents/parse",
    response_model=ParseResponse,
    summary="同步解析 PDF 或图像文档",
)
def parse_document(
    file: Annotated[UploadFile, File(description="需要解析的 PDF 或图像文件")],
    enable_id_card_ocr: IdCardOcrQuery = None,
    enable_page_ocr: PageOcrQuery = None,
    enable_credential_fallback: CredentialFallbackQuery = None,
    enable_credential_segmentation: CredentialSegmentationQuery = False,
    enable_credential_verification: CredentialVerificationQuery = None,
) -> ParseResponse:
    """逐页提交 PDF，或解析单张图像。"""
    return _parse_document(
        file,
        parse_pdf,
        enable_id_card_ocr,
        enable_page_ocr,
        enable_credential_fallback,
        segment_credentials=enable_credential_segmentation,
        enable_credential_verification=enable_credential_verification,
    )


@app.post(
    "/api/v1/documents/parse-whole",
    response_model=ParseResponse,
    summary="整份提交 PDF 或同步解析图像",
)
def parse_document_whole(
    file: Annotated[UploadFile, File(description="需要解析的 PDF 或图像文件")],
    enable_id_card_ocr: IdCardOcrQuery = None,
    enable_page_ocr: PageOcrQuery = None,
    enable_credential_fallback: CredentialFallbackQuery = None,
    enable_credential_segmentation: CredentialSegmentationQuery = False,
    enable_credential_verification: CredentialVerificationQuery = None,
) -> ParseResponse:
    return _parse_document(
        file,
        parse_pdf_whole,
        enable_id_card_ocr,
        enable_page_ocr,
        enable_credential_fallback,
        segment_credentials=enable_credential_segmentation,
        enable_credential_verification=enable_credential_verification,
    )


@app.post(
    "/api/v1/documents/parse-split",
    response_model=ParseResponse,
    summary="并发解析最多四段 PDF 或同步解析图像",
)
def parse_document_split(
    file: Annotated[UploadFile, File(description="需要解析的 PDF 或图像文件")],
    enable_id_card_ocr: IdCardOcrQuery = None,
    enable_page_ocr: PageOcrQuery = None,
    enable_credential_fallback: CredentialFallbackQuery = None,
    enable_credential_segmentation: CredentialSegmentationQuery = False,
    enable_credential_verification: CredentialVerificationQuery = None,
) -> ParseResponse:
    return _parse_document(
        file,
        parse_pdf_split,
        enable_id_card_ocr,
        enable_page_ocr,
        enable_credential_fallback,
        segment_credentials=enable_credential_segmentation,
        enable_credential_verification=enable_credential_verification,
    )


class _PdfParser(Protocol):
    def __call__(
        self, path: Path, settings: Settings, *, candidates: CredentialCandidates | None = None
    ) -> Awaitable[ParseResponse]: ...


def _parse_document(
    file: UploadFile,
    pdf_parser: _PdfParser,
    enable_id_card_ocr: bool | None = None,
    enable_page_ocr: bool | None = None,
    enable_credential_fallback: bool | None = None,
    *,
    segment_credentials: bool = False,
    enable_credential_verification: bool | None = None,
) -> ParseResponse:
    input_kind = _validate_document_upload(file)

    with TemporaryDirectory(prefix="pdf-parser-document-") as temp_dir:
        suffix = Path(file.filename or "").suffix.lower()
        input_path = Path(temp_dir) / f"input{suffix}"
        with input_path.open("wb") as target:
            shutil.copyfileobj(file.file, target)
        if input_path.stat().st_size == 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="上传文件不能为空")
        if input_kind == "image" and detect_image_format(input_path.read_bytes()) is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="上传文件不是有效的受支持图像",
            )

        settings = Settings(timeout_seconds=DOCUMENT_TIMEOUT_SECONDS)
        if enable_id_card_ocr is not None:
            settings.id_card_enabled = enable_id_card_ocr
        if enable_page_ocr is not None:
            settings.page_ocr_enabled = enable_page_ocr

        if segment_credentials and not settings.page_ocr_enabled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="enable_credential_segmentation=true 需要启用页级 OCR",
            )

        if enable_credential_fallback is True and not settings.page_ocr_enabled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="enable_credential_fallback=true 需要启用页级 OCR",
            )
        if enable_credential_fallback is not None:
            settings.page_ocr_credential_fallback_enabled = enable_credential_fallback
        candidates = (
            CredentialCandidates(settings)
            if settings.page_ocr_enabled and settings.page_ocr_credential_fallback_enabled
            else None
        )
        if enable_credential_verification is True and candidates is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="enable_credential_verification=true 需要启用页级 OCR 和证件按需补读",
            )
        if enable_credential_verification is not None:
            settings.page_ocr_credential_verification_enabled = enable_credential_verification

        async def parse_input() -> ParseResponse:
            if input_kind == "pdf":
                if candidates is None:
                    return await pdf_parser(input_path, settings)
                return await pdf_parser(input_path, settings, candidates=candidates)
            if candidates is None:
                return await parse_image(input_path, settings=settings)
            return await parse_image(input_path, settings=settings, candidates=candidates)

        parser = (
            parse_with_page_ocr(
                input_path,
                settings,
                parse_input,
                is_image=input_kind == "image",
                candidates=candidates,
                segment_credentials=segment_credentials,
            )
            if settings.page_ocr_enabled
            else parse_input()
        )
        try:
            return asyncio.run(asyncio.wait_for(parser, timeout=DOCUMENT_TIMEOUT_SECONDS))
        except TimeoutError as exc:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=f"文档处理超过 {int(DOCUMENT_TIMEOUT_SECONDS)} 秒",
            ) from exc
        except (InvalidPdfError, InvalidImageError) as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except (PaddleXError, SystemOneError, VlmOcrError, httpx.HTTPError) as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="文档临时文件处理失败",
            ) from exc


@app.post(
    "/api/v1/receipts/recognize",
    status_code=status.HTTP_501_NOT_IMPLEMENTED,
    summary="同步识别票据",
)
def recognize_receipt(
    file: Annotated[UploadFile, File(description="需要识别的票据 PDF 或图像")],
) -> None:
    """预留票据识别入口。"""
    _validate_upload(
        file,
        allowed_suffixes=_RECEIPT_SUFFIXES,
        allowed_content_types=_RECEIPT_CONTENT_TYPES,
        expected="PDF 或图像票据",
    )
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail=(
            "票据识别接口已预留，识别逻辑尚未实现"
            f"（处理超时配置为 {int(RECEIPT_TIMEOUT_SECONDS)} 秒）"
        ),
    )


def _validate_document_upload(file: UploadFile) -> Literal["pdf", "image"]:
    suffix = Path(file.filename or "").suffix.lower()
    content_type = (file.content_type or "").lower()
    if suffix in _DOCUMENT_PDF_SUFFIXES and content_type in _DOCUMENT_PDF_CONTENT_TYPES:
        return "pdf"
    if _IMAGE_CONTENT_TYPES_BY_SUFFIX.get(suffix) == content_type:
        return "image"
    raise HTTPException(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        detail="仅支持上传 PDF 或 BMP/JPEG/PNG/TIFF/WEBP 图像文件",
    )


def _validate_upload(
    file: UploadFile,
    *,
    allowed_suffixes: set[str],
    allowed_content_types: set[str],
    expected: str,
) -> None:
    suffix = Path(file.filename or "").suffix.lower()
    content_type = (file.content_type or "").lower()
    if suffix not in allowed_suffixes or content_type not in allowed_content_types:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"仅支持上传{expected}",
        )
