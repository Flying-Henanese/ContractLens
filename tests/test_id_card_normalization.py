from time import perf_counter

import pytest

from pdf_parser.models import IdCardDetail, IdCardOffshoreDetail, PageResult
from pdf_parser.normalization.id_card import (
    RecognizedIdCard,
    extract_mainland_fields,
    extract_offshore_fields,
)
from pdf_parser.normalization.paddlex import normalize_page

_SYNTHETIC_NUMBER = "000000200001011235"


@pytest.mark.parametrize(
    ("text", "side", "status", "warnings"),
    [
        (f"姓名样例 性新男 出车2000年1月1日\n{_SYNTHETIC_NUMBER}", "front", "valid", []),
        (
            f"姓名样例 性别女 出生2001-01-01\n公民身份号码{_SYNTHETIC_NUMBER}",
            "front",
            "valid",
            ["birth_date_mismatch", "gender_mismatch"],
        ),
        (
            f"姓名样例\n公民身份号码{_SYNTHETIC_NUMBER[:-1]}0",
            "front",
            "invalid_checksum",
            ["checksum_mismatch"],
        ),
        (
            "姓名样例\n公民身份号码123",
            "front",
            "invalid_checksum",
            ["missing_id_number", "invalid_id_number_format"],
        ),
        ("姓名样例\n公民身份号码", "front", "incomplete", ["missing_id_number"]),
        ("居民身份证\n签发机关样例机关\n有效期限2020.01.01-2030.01.01", "back", "unapplicable", []),
        ("居民身份证\n签发机关样例机关", "back", "incomplete", ["missing_valid_period"]),
        ("无法辨认", "unknown", "unapplicable", []),
    ],
)
def test_mainland_card_validation(text, side, status, warnings):
    fields, parsed_side, validation = extract_mainland_fields(text)
    assert parsed_side == side
    assert validation.status == status
    assert validation.warnings == warnings
    if "出车" in text:
        assert fields.name == "样例"
        assert fields.birth_date == "2000-01-01"
        assert fields.id_number == _SYNTHETIC_NUMBER


def test_offshore_fields_and_mrz():
    fields = extract_offshore_fields(
        "Surname: SAMPLE\nGiven names: TEST\nPassport No. ABC1234\n"
        "Date of Birth: 2000-01-01\nSex: M\nDate of Expiry: 2030-01-01\n"
        "P<XXXSAMPLE<<TEST<<<<<<<<<<<<<<<<<<<<<<<<<<<"
    )
    assert fields.name == "SAMPLE TEST"
    assert fields.document_number == "ABC1234"
    assert fields.birth_date == "2000-01-01"
    assert fields.gender == "男"
    assert fields.valid_period == "2030-01-01"
    assert len(fields.mrz_lines) == 1


def test_page_matches_picture_by_iou_inserts_other_card_and_keeps_seal_references():
    page = normalize_page(
        {
            "prunedResult": {
                "width": 700,
                "height": 900,
                "parsing_res_list": [
                    {"block_label": "text", "block_bbox": [10, 10, 90, 40], "text": "正文"},
                    {"block_label": "image", "block_bbox": [10, 100, 306, 250]},
                    {"block_label": "seal", "block_bbox": [10, 600, 90, 670]},
                ],
            }
        },
        2,
        perf_counter(),
        id_cards=[
            RecognizedIdCard((15, 300, 300, 460), "id_card_offshore", 0.9, "护照号码ABC"),
            RecognizedIdCard((10, 100, 305, 250), "id_card", 0.99, "姓名：___ 样例\r\n性别男"),
        ],
    )

    assert [detail.type for detail in page.document_details] == [
        "Text",
        "IdCard",
        "IdCardOffshore",
        "Seal",
    ]
    mainland, offshore = page.document_details[1:3]
    assert isinstance(mainland, IdCardDetail)
    assert isinstance(offshore, IdCardOffshoreDetail)
    assert mainland.layout_bbox == [10, 100, 306, 250]
    assert mainland.fields.name == "样例"
    assert offshore.layout_bbox == [15, 300, 300, 460]
    assert [item.target_id for item in page.content_references] == [
        "page-2-id-card-1",
        "page-2-id-card-offshore-1",
        "page-2-seal-1",
    ]
    assert all(
        page.document_content[ref.start_offset : ref.end_offset] == ref.token
        for ref in page.content_references
    )
    assert PageResult.model_validate(page.model_dump()) == page


def test_enhancement_preserves_markdown_fallback_and_offsets():
    page = normalize_page(
        {"markdown": {"text": "来自 Markdown 的正文"}},
        1,
        perf_counter(),
        id_cards=[RecognizedIdCard((1, 2, 200, 100), "id_card", 0.9, "姓名样例")],
    )
    assert page.document_content.startswith("来自 Markdown 的正文\n[身份证1]")
    reference = page.content_references[0]
    assert page.document_content[reference.start_offset : reference.end_offset] == "[身份证1]"
