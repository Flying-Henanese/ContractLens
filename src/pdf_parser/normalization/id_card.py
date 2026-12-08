from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pdf_parser.models import (
    DocumentDetail,
    IdCardDetail,
    IdCardFields,
    IdCardOffshoreDetail,
    IdCardValidation,
    OffshoreIdCardFields,
)

CardSide = Literal["front", "back", "both", "unknown"]

_MAINLAND_LABELS = re.compile(
    r"(?P<name>姓\s*名)|(?P<gender>性[ \t]*[别別新])|(?P<ethnicity>民\s*族)|"
    r"(?P<birth_date>出[ \t]*[生车]|쓰)|(?P<address>[住任][ \t]*址)|"
    r"(?P<id_number>公民[ \t]*身份[ \t]*号码|身份证号(?:码)?)|"
    r"(?P<issuing_authority>签发[ \t]*机关)|(?P<valid_period>有效(?:期[ \t]*限|期(?:至)?))"
)
_OFFSHORE_LABELS = re.compile(
    r"(?P<name>姓[ \t]*名|\b(?:given names?|full name|name)\b)|"
    r"(?P<surname>姓氏|\bsurname\b)|"
    r"(?P<document_number>证件[ \t]*(?:号(?:码)?|编号)|护照[ \t]*(?:号(?:码)?|编号)|"
    r"通行证[ \t]*(?:号(?:码)?|编号)|\b(?:passport|document)[ \t]+(?:no\b\.?|number\b))|"
    r"(?P<birth_date>出生日期|出生|\bdate of birth\b)|(?P<gender>性[ \t]*别|\bsex\b)|"
    r"(?P<valid_period>有效期限|有效期(?:至)?|\b(?:date of expiry|expiry date)\b)",
    re.IGNORECASE,
)
_ID_NUMBER = re.compile(r"(?<![0-9])(?:[0-9][ \t]*){17}[0-9Xx](?![0-9A-Za-z])")
_BIRTH_DATE = re.compile(
    r"(?<![0-9])(?:([0-9]{4})[ \t]*(?:年|[./-])[ \t]*"
    r"([0-9]{1,2})[ \t]*(?:月|[./-])[ \t]*([0-9]{1,2})|"
    r"([0-9]{4})([0-9]{2})([0-9]{2}))(?![0-9])"
)
_MRZ = re.compile(r"[A-Z0-9<]{20,44}")
_CHECKSUM_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CHECKSUM_VALUES = "10X98765432"
_FRONT_FIELDS = ("name", "gender", "ethnicity", "birth_date", "address", "id_number")
_BACK_FIELDS = ("issuing_authority", "valid_period")
_MAINLAND_DISPLAY = (
    ("name", "姓名"),
    ("gender", "性别"),
    ("ethnicity", "民族"),
    ("birth_date", "出生"),
    ("address", "住址"),
    ("id_number", "公民身份号码"),
    ("issuing_authority", "签发机关"),
    ("valid_period", "有效期限"),
)


@dataclass(frozen=True)
class RecognizedIdCard:
    bbox: tuple[int, int, int, int]
    choice: Literal["id_card", "id_card_offshore"]
    confidence: float
    raw_text: str


def make_id_card_detail(
    card: RecognizedIdCard, layout: DocumentDetail, page_num: int, index: int
) -> IdCardDetail | IdCardOffshoreDetail:
    raw_text = card.raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    cleaned = re.sub(r"_{2,}", "", raw_text).strip()
    layout_fields = layout.model_dump(
        include={
            "position",
            "layout_score",
            "layout_order",
            "layout_reading_index",
            "layout_bbox",
            "layout_fallback_text",
        }
    )
    if card.choice == "id_card_offshore":
        token = f"[境外证件{index}]"
        return IdCardOffshoreDetail(
            **layout_fields,
            id_card_id=f"page-{page_num}-id-card-offshore-{index}",
            id_card_index=index,
            reference_token=token,
            classifier_confidence=card.confidence,
            raw_text=raw_text,
            fields=extract_offshore_fields(cleaned),
            validation=IdCardValidation(status="unapplicable"),
            text=f"{token}\n{cleaned}" if cleaned else token,
        )

    token = f"[身份证{index}]"
    fields, side, validation = extract_mainland_fields(cleaned)
    values = fields.model_dump()
    lines = [f"{label}：{values[key]}" for key, label in _MAINLAND_DISPLAY if values[key]]
    content = "\n".join(lines) or cleaned
    return IdCardDetail(
        **layout_fields,
        id_card_id=f"page-{page_num}-id-card-{index}",
        id_card_index=index,
        reference_token=token,
        card_side=side,
        classifier_confidence=card.confidence,
        raw_text=raw_text,
        fields=fields,
        validation=validation,
        text=f"{token}\n{content}" if content else token,
    )


def extract_mainland_fields(text: str) -> tuple[IdCardFields, CardSide, IdCardValidation]:
    normalized = unicodedata.normalize("NFKC", text)
    labels = _split_fields(normalized, _MAINLAND_LABELS)
    id_number_text = labels.get("id_number")
    id_match = _ID_NUMBER.search(id_number_text or normalized)
    id_number = re.sub(r"\s+", "", id_match[0]).upper() if id_match else None
    fields = IdCardFields(
        name=_first_line(labels.get("name")),
        gender=_gender(labels.get("gender")),
        ethnicity=_first_line(labels.get("ethnicity")),
        birth_date=_birth_date(labels.get("birth_date")),
        address=labels.get("address"),
        id_number=id_number,
        issuing_authority=labels.get("issuing_authority"),
        valid_period=_first_line(labels.get("valid_period")),
    )
    front = id_number is not None or any(key in labels for key in _FRONT_FIELDS)
    back = any(key in labels for key in _BACK_FIELDS) or bool(
        re.search(r"(?m)^[ \t]*(?:中华人民共和国[ \t]*)?居民身份证[ \t]*$", normalized)
    )
    side: CardSide = "unknown"
    if front:
        side = "both" if back else "front"
    elif back:
        side = "back"
    return fields, side, _validate_mainland(fields, side, id_number_text)


def extract_offshore_fields(text: str) -> OffshoreIdCardFields:
    labels = _split_fields(unicodedata.normalize("NFKC", text), _OFFSHORE_LABELS)
    name = _first_line(labels.get("name"))
    surname = _first_line(labels.get("surname"))
    mrz_lines = [re.sub(r"\s+", "", line).upper() for line in text.splitlines()]
    return OffshoreIdCardFields(
        name=" ".join(part for part in (surname, name) if part) or None,
        document_number=_first_line(labels.get("document_number")),
        birth_date=_birth_date(labels.get("birth_date")),
        gender=_gender(labels.get("gender")),
        valid_period=_first_line(labels.get("valid_period")),
        mrz_lines=[line for line in mrz_lines if "<" in line and _MRZ.fullmatch(line)],
    )


def _split_fields(text: str, pattern: re.Pattern[str]) -> dict[str, str]:
    labels = list(pattern.finditer(text))
    values = {}
    for index, match in enumerate(labels):
        end = labels[index + 1].start() if index + 1 < len(labels) else len(text)
        value = text[match.end() : end].strip(" \t\n:：_")
        key = match.lastgroup
        if key is not None and not values.get(key):
            values[key] = value
    return values


def _first_line(value: str | None) -> str | None:
    return value.splitlines()[0].strip() if value else None


def _gender(value: str | None) -> str | None:
    if not value:
        return None
    match = re.match(r"(男|女|MALE\b|FEMALE\b|M\b|F\b)", value, re.IGNORECASE)
    if match is None:
        return None
    return "男" if match[0].upper() in {"男", "M", "MALE"} else "女"


def _birth_date(value: str | None) -> str | None:
    match = _BIRTH_DATE.search(value or "")
    if match is None:
        return None
    year, month, day = (int(part) for part in match.groups() if part is not None)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _validate_mainland(
    fields: IdCardFields, side: CardSide, id_number_text: str | None
) -> IdCardValidation:
    required = {
        "front": ("name", "id_number"),
        "both": ("name", "id_number"),
        "back": _BACK_FIELDS,
        "unknown": (),
    }
    warnings = [f"missing_{name}" for name in required[side] if not getattr(fields, name)]
    incomplete = bool(warnings)
    number = fields.id_number
    invalid = bool(id_number_text and number is None)
    if invalid:
        warnings.append("invalid_id_number_format")
    if number:
        invalid = not id_number_checksum_matches(number)
        if invalid:
            warnings.append("checksum_mismatch")
        if fields.birth_date and fields.birth_date.replace("-", "") != number[6:14]:
            warnings.append("birth_date_mismatch")
        if fields.gender and (int(number[16]) % 2 == 1) != (fields.gender == "男"):
            warnings.append("gender_mismatch")
    if invalid:
        return IdCardValidation(status="invalid_checksum", warnings=warnings)
    if incomplete:
        return IdCardValidation(status="incomplete", warnings=warnings)
    if side in {"back", "unknown"}:
        return IdCardValidation(status="unapplicable", warnings=warnings)
    return IdCardValidation(status="valid", warnings=warnings)


def id_number_checksum_matches(number: str) -> bool:
    total = sum(
        int(digit) * weight for digit, weight in zip(number[:17], _CHECKSUM_WEIGHTS, strict=True)
    )
    return number[-1] == _CHECKSUM_VALUES[total % 11]
