class PdfParserError(RuntimeError):
    """Base exception for user-facing parser failures."""


class InvalidPdfError(PdfParserError):
    """The input PDF cannot be processed."""


class InvalidImageError(PdfParserError):
    """The input image cannot be processed."""


class PaddleXError(PdfParserError):
    """The remote PaddleX service returned an invalid or failed response."""

    def __init__(self, message: str, *, safe_message: str | None = None) -> None:
        super().__init__(message)
        self.safe_message = message if safe_message is None else safe_message


class SystemOneError(PdfParserError):
    """The ID document classifier could not complete the request."""


class VlmOcrError(PdfParserError):
    """The ID document OCR service could not complete the request."""


class VlmOcrRepetitiveTruncationError(VlmOcrError):
    """A whole-page OCR completion reached its limit in a repetition loop."""
