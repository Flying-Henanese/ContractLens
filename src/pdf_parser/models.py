from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Point(BaseModel):
    x: int
    y: int


class Position(BaseModel):
    points: list[Point]


class DocumentDetail(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: str
    text: str = ""
    position: list[Position] = Field(default_factory=list)
    layout_label: str
    layout_mapped_type: str
    layout_score: float | None = None
    layout_order: float
    layout_reading_index: int
    layout_bbox: list[int]
    layout_fallback_text: str = ""


class SealText(BaseModel):
    text: str
    ocr_confidence: float | None = None
    position: list[Position] = Field(default_factory=list)
    layout_bbox: list[int] = Field(default_factory=list)


class SealDetail(DocumentDetail):
    type: Literal["Seal"] = "Seal"
    layout_label: Literal["seal"] = "seal"
    layout_mapped_type: Literal["Seal"] = "Seal"
    seal_id: str
    seal_index: int
    reference_token: str
    seal_region_bbox: list[int] = Field(default_factory=list)
    coordinate_space: Literal["page_pixels_top_left"] = "page_pixels_top_left"
    texts: list[SealText] = Field(default_factory=list)


class IdCardFields(BaseModel):
    name: str | None = None
    gender: str | None = None
    ethnicity: str | None = None
    birth_date: str | None = None
    address: str | None = None
    id_number: str | None = None
    issuing_authority: str | None = None
    valid_period: str | None = None


class OffshoreIdCardFields(BaseModel):
    name: str | None = None
    document_number: str | None = None
    birth_date: str | None = None
    gender: str | None = None
    valid_period: str | None = None
    mrz_lines: list[str] = Field(default_factory=list)


class IdCardValidation(BaseModel):
    status: Literal["invalid_checksum", "incomplete", "unapplicable", "valid"]
    warnings: list[str] = Field(default_factory=list)


class IdCardDetail(DocumentDetail):
    type: Literal["IdCard"] = "IdCard"
    layout_label: Literal["image"] = "image"
    layout_mapped_type: Literal["IdCard"] = "IdCard"
    id_card_id: str
    id_card_index: int
    reference_token: str
    card_side: Literal["front", "back", "both", "unknown"]
    classifier_confidence: float = Field(ge=0, le=1)
    raw_text: str
    fields: IdCardFields
    validation: IdCardValidation


class IdCardOffshoreDetail(DocumentDetail):
    type: Literal["IdCardOffshore"] = "IdCardOffshore"
    layout_label: Literal["image"] = "image"
    layout_mapped_type: Literal["IdCardOffshore"] = "IdCardOffshore"
    id_card_id: str
    id_card_index: int
    reference_token: str
    classifier_confidence: float = Field(ge=0, le=1)
    raw_text: str
    fields: OffshoreIdCardFields
    validation: IdCardValidation


class ContentReference(BaseModel):
    token: str
    target_type: Literal["Seal", "IdCard", "IdCardOffshore"] = "Seal"
    target_id: str
    start_offset: int
    end_offset: int


PageLabel = Literal["id_card", "electronic_credential", "certificate"]


class PageOcrContent(BaseModel):
    type: Literal["text"] = "text"
    source: Literal["ocr"] = "ocr"
    text: str
    document_type: Literal["id_card", "certificate"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


CredentialType = Literal["mainland_id_card", "offshore_id_card", "unknown"]
CredentialSide = Literal["front", "back", "unknown"]
CredentialReadSource = Literal["page_ocr", "crop_ocr"]
CredentialBBox = tuple[int, int, int, int]


class CredentialFields(IdCardFields):
    document_number: str | None = None
    mrz_lines: list[str] | None = None


class CredentialEvidence(BaseModel):
    source: CredentialReadSource
    bbox: CredentialBBox | None = Field(default=None, exclude_if=lambda value: value is None)


class CredentialConflictValue(CredentialEvidence):
    value: str


class CredentialFieldVerification(BaseModel):
    decision: Literal["match", "mismatch", "unclear", "unlocated", "ambiguous"]
    confidence: float | None = Field(
        default=None, ge=0, le=1, strict=True, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def check_confidence(self) -> CredentialFieldVerification:
        is_field_vote = self.decision in {"match", "mismatch", "unclear"}
        if is_field_vote != (self.confidence is not None):
            raise ValueError("confidence is required exactly for visual field votes")
        return self


class PageCredential(BaseModel):
    credential_type: CredentialType
    card_side: CredentialSide
    source: Literal["page_ocr", "crop_ocr", "mixed", "none"]
    bbox: CredentialBBox | None = Field(default=None, exclude_if=lambda value: value is None)
    fields: CredentialFields = Field(default_factory=CredentialFields)
    field_sources: dict[str, list[CredentialEvidence]] = Field(default_factory=dict)
    validation: IdCardValidation
    verification_status: Literal[
        "cross_checked", "single_read_unverified", "incomplete", "conflict"
    ]
    needs_review: bool
    conflicts: dict[str, list[CredentialConflictValue]] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    field_verifications: dict[str, CredentialFieldVerification] = Field(
        default_factory=dict, min_length=1, exclude_if=lambda value: not value
    )


class PageResult(BaseModel):
    page_num: int
    document_content: str
    image_width: int
    image_height: int
    document_details: list[SealDetail | IdCardDetail | IdCardOffshoreDetail | DocumentDetail] = (
        Field(default_factory=list)
    )
    content_references: list[ContentReference] = Field(default_factory=list)
    parse_time: float
    page_labels: list[PageLabel] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    page_ocr_contents: list[PageOcrContent] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    page_credentials: list[PageCredential] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def require_structured_details(self) -> PageResult:
        model_by_type = {
            "Seal": SealDetail,
            "IdCard": IdCardDetail,
            "IdCardOffshore": IdCardOffshoreDetail,
        }
        for detail in self.document_details:
            model = model_by_type.get(detail.type)
            if model is not None and not isinstance(detail, model):
                raise ValueError(f"type={detail.type} 的文档元素必须使用 {model.__name__}")
        return self


class ResultData(BaseModel):
    task_id: str = ""
    file_url: str = ""
    status: int = 4
    message: str = ""
    doc_recognize_result: list[PageResult]
    aigc: dict[str, Any] = Field(
        default_factory=lambda: {
            "Label": "AIGCLabelType.AI_GENERATED",
            "ProcessingTypes": ["ocr"],
        }
    )


class ParseResponse(BaseModel):
    code: str = "success"
    message: str = ""
    tips: str | None = None
    data: ResultData
